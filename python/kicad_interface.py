#!/usr/bin/env python3
"""
KiCAD Python Interface Script for Model Context Protocol

This script handles communication between the MCP TypeScript server
and KiCAD's Python API (pcbnew). It receives commands via stdin as
JSON and returns responses via stdout also as JSON.
"""

import hashlib
import json
import logging
import math
import os
import re
import shutil
import sys
import time
import traceback
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Fix cairo DLL loading on Windows before any cairocffi import.
# cairocffi uses cffi's ffi.dlopen('cairo-2') which needs the DLL on PATH.
# utils.kicad_roots needs only the standard library, so it can run this early.
if sys.platform == "win32":
    from utils.kicad_roots import ensure_cairo_on_path

    ensure_cairo_on_path([os.environ.get("PYTHONPATH", ""), str(Path(sys.executable).parent)])

# Import pymupdf before anything imports pcbnew. Both are SWIG modules, and on
# builds that share a SWIG runtime, pymupdf loading second makes pcbnew loops
# such as `for d in board.GetDrawings()` fail with "'SwigPyIterator' object has
# no attribute 'next'" (#479). The view tools also re-register pcbnew's class
# after importing pymupdf. See utils/swig_compat.py.
from utils.swig_compat import preload_pymupdf

preload_pymupdf()

import sexpdata
from annotations import AnnotationLoader
from commands.wire_manager import WireManager
from resources.resource_definitions import RESOURCE_DEFINITIONS, handle_resource_read

# Import tool schemas, resource definitions, and IPC API annotations
from schemas.tool_schemas import TOOL_SCHEMAS

_annotation_loader = AnnotationLoader()


def _parse_log_level() -> int:
    """Return the configured Python log level from the MCP environment.

    Honors KICAD_MCP_LOG_LEVEL (preferred) or LOG_LEVEL; defaults to INFO.
    Accepts common aliases (WARN, FATAL) and an OFF/NONE/0 kill switch.
    """
    raw_level = os.environ.get("KICAD_MCP_LOG_LEVEL") or os.environ.get("LOG_LEVEL") or "INFO"
    normalized = raw_level.strip().upper()
    aliases = {
        "WARN": "WARNING",
        "FATAL": "CRITICAL",
        "OFF": "OFF",
        "NONE": "OFF",
        "FALSE": "OFF",
        "0": "OFF",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized == "OFF":
        return logging.CRITICAL + 1
    return {
        "CRITICAL": logging.CRITICAL,
        "ERROR": logging.ERROR,
        "WARNING": logging.WARNING,
        "INFO": logging.INFO,
        "DEBUG": logging.DEBUG,
    }.get(normalized, logging.INFO)


def _parse_positive_int_env(name: str, default: int) -> int:
    """Return a non-negative int from env var ``name``, or ``default``."""
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return value if value >= 0 else default


def _env_flag_enabled(name: str) -> bool:
    """Return True when env var ``name`` is a truthy flag (1/true/yes/on)."""
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


_LOG_LEVEL = _parse_log_level()


class _TolerantRotatingFileHandler(RotatingFileHandler):
    """A RotatingFileHandler whose failed rollover is not a logging error.

    Rotation renames the live log file, and on Windows that rename fails with
    WinError 32 for as long as any other process holds the file open (an
    antivirus scanner, a search indexer, a ``tail``). The stock handler then
    prints a "--- Logging error ---" traceback to stderr for every record and
    writes nothing more to the file: each emit re-attempts the rename, fails
    again, and drops the record (#405).

    Here a failed rollover keeps the current file open for writing instead,
    warns once on stderr, and waits a minute before trying to rotate again.
    The file can exceed ``maxBytes`` while the lock lasts; rotation resumes
    at the first attempt after it is released.
    """

    _RETRY_SECONDS = 60.0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._next_rollover_attempt = 0.0
        self._rollover_warned = False

    def shouldRollover(self, record: logging.LogRecord) -> int:  # noqa: N802 - stdlib name
        if time.monotonic() < self._next_rollover_attempt:
            return 0
        return super().shouldRollover(record)

    def doRollover(self) -> None:  # noqa: N802 - stdlib name
        try:
            super().doRollover()
            self._next_rollover_attempt = 0.0
        except OSError as exc:
            self._next_rollover_attempt = time.monotonic() + self._RETRY_SECONDS
            if not self._rollover_warned:
                self._rollover_warned = True
                sys.stderr.write(
                    f"kicad_interface: log rotation of {self.baseFilename} failed "
                    f"({exc}); continuing in the current file\n"
                )
            # The base class closed the stream before the rename attempt;
            # reopen it (append mode) so the record that triggered the
            # rollover, and every later one, still lands in the file.
            if self.stream is None and not self.delay:
                self.stream = self._open()


# Configure logging.
# The file handler rotates (default 10 MB x 3 backups) so the log can never
# grow without bound (issue #181); the level honors the environment instead of
# being hardcoded to DEBUG. If ~/.kicad-mcp/logs isn't writable (sandboxed test
# envs, restricted CI runners) we fall back to console-only logging so importing
# this module never crashes.
try:
    log_dir = Path.home() / ".kicad-mcp" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    # One log file per process (#373): multiple concurrent servers rotating
    # the same file collide on Windows (WinError 32 -- the file is locked by
    # whichever sibling holds it open), killing the rotation and the logging.
    log_file = str(log_dir / f"kicad_interface-{os.getpid()}.log")
    # Best-effort sweep of logs from dead processes so per-PID naming cannot
    # accumulate without bound (the concern that motivated #181's rotation).
    try:
        _cutoff = time.time() - 7 * 24 * 3600
        for _old_log in log_dir.glob("kicad_interface-*.log*"):
            if _old_log.stat().st_mtime < _cutoff:
                _old_log.unlink()
    except OSError:
        pass
    max_log_bytes = _parse_positive_int_env("KICAD_MCP_LOG_MAX_BYTES", 10 * 1024 * 1024)
    backup_count = _parse_positive_int_env("KICAD_MCP_LOG_BACKUP_COUNT", 3)
    if max_log_bytes:
        log_handler: logging.Handler = _TolerantRotatingFileHandler(
            log_file,
            maxBytes=max_log_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
    else:
        log_handler = logging.FileHandler(log_file, encoding="utf-8")
    logging.basicConfig(
        level=_LOG_LEVEL,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[log_handler],
        force=True,
    )
except (OSError, PermissionError):
    logging.basicConfig(
        level=_LOG_LEVEL,
        format="%(asctime)s [%(levelname)s] %(message)s",
        force=True,
    )
logger = logging.getLogger("kicad_interface")

# kicad-skip's S-expression parser emits per-node DEBUG logs that can fill disks
# during hierarchy traversal (issue #181). Keep those quiet unless explicitly
# enabled via KICAD_MCP_DEBUG_SKIP.
_SKIP_LOG_LEVEL = logging.DEBUG if _env_flag_enabled("KICAD_MCP_DEBUG_SKIP") else logging.WARNING
for _skip_logger_name in ("skip", "skip.sexp", "skip.sexp.parser", "skip.sexp.sourcefile"):
    logging.getLogger(_skip_logger_name).setLevel(_SKIP_LOG_LEVEL)

# Log Python environment details
logger.info(f"Python version: {sys.version}")
logger.info(f"Python executable: {sys.executable}")
logger.info(f"Platform: {sys.platform}")
logger.info(f"Working directory: {Path.cwd()}")

# Windows-specific diagnostics
if sys.platform == "win32":
    logger.info("=== Windows Environment Diagnostics ===")
    logger.info(f"PYTHONPATH: {os.environ.get('PYTHONPATH', 'NOT SET')}")
    logger.info(f"PATH: {os.environ.get('PATH', 'NOT SET')[:200]}...")  # Truncate PATH

    # Check for common KiCAD installations
    common_kicad_paths = [r"C:\Program Files\KiCad", r"C:\Program Files (x86)\KiCad"]

    found_kicad = False
    for base_path in common_kicad_paths:
        base = Path(base_path)
        if base.exists():
            logger.info(f"Found KiCAD installation at: {base}")
            # List versions
            try:
                version_dirs = [d for d in base.iterdir() if d.is_dir()]
                logger.info(f"  Versions found: {', '.join(d.name for d in version_dirs)}")
                for version_dir in version_dirs:
                    python_path = version_dir / "lib" / "python3" / "dist-packages"
                    if python_path.exists():
                        logger.info(f"  ✓ Python path exists: {python_path}")
                        found_kicad = True
                    else:
                        logger.warning(f"  ✗ Python path missing: {python_path}")
            except Exception as e:
                logger.warning(f"  Could not list versions: {e}")

    if not found_kicad:
        logger.warning("No KiCAD installations found in standard locations!")
        logger.warning(
            "Please ensure KiCAD 9.0+ is installed from https://www.kicad.org/download/windows/"
        )

    logger.info("========================================")

# Add utils directory to path for imports
utils_dir = str(Path(__file__).parent)
if utils_dir not in sys.path:
    sys.path.insert(0, utils_dir)

# Import platform helper and add KiCAD paths
from utils.kicad_cli import kicad_cli_not_found_message, resolve_kicad_cli
from utils.kicad_process import KiCADProcessManager, check_and_launch_kicad
from utils.platform_helper import PlatformHelper
from utils.project_settings_guard import preserve_project_settings
from utils.sexpr_format import QUOTED_VALUE_SKIP
from utils.subprocess_flags import windows_no_console_flags

from utils import interactive_schematic

logger.info(f"Detecting KiCAD Python paths for {PlatformHelper.get_platform_name()}...")
paths_added = PlatformHelper.add_kicad_to_python_path()

if paths_added:
    logger.info("Successfully added KiCAD Python paths to sys.path")
else:
    logger.warning("No KiCAD Python paths found - attempting to import pcbnew from system path")

logger.info(f"Current Python path: {sys.path}")

# Check if auto-launch is enabled
AUTO_LAUNCH_KICAD = os.environ.get("KICAD_AUTO_LAUNCH", "false").lower() == "true"
if AUTO_LAUNCH_KICAD:
    logger.info("KiCAD auto-launch enabled")

# Check which backend to use
# KICAD_BACKEND can be: 'auto', 'ipc', or 'swig'
KICAD_BACKEND = os.environ.get("KICAD_BACKEND", "auto").lower()
logger.info(f"KiCAD backend preference: {KICAD_BACKEND}")

# Schematic tools edit the .kicad_sch file on disk. When the schematic is open
# in KiCad, saving there overwrites those edits, so they are refused unless
# this is set (see _refuse_if_schematic_open).
ALLOW_OPEN_SCHEMATIC_EDITS = (
    os.environ.get("KICAD_ALLOW_OPEN_SCHEMATIC_EDITS", "false").lower() == "true"
)

# Try to use IPC backend first if available and preferred
USE_IPC_BACKEND = False
ipc_backend = None

if KICAD_BACKEND in ("auto", "ipc"):
    try:
        logger.info("Checking IPC backend availability...")
        from kicad_api.ipc_backend import IPCBackend

        # Try to connect to running KiCAD
        ipc_backend = IPCBackend()
        if ipc_backend.connect():
            USE_IPC_BACKEND = True
            logger.info(f"✓ Using IPC backend - real-time UI sync enabled!")
            logger.info(f"  KiCAD version: {ipc_backend.get_version()}")
        else:
            logger.info("IPC backend available but KiCAD not running with IPC enabled")
            ipc_backend = None
    except ImportError:
        logger.info("IPC backend not available (kicad-python not installed)")
    except Exception as e:
        logger.info(f"IPC backend connection failed: {e}")
        ipc_backend = None

if KICAD_BACKEND == "ipc" and not USE_IPC_BACKEND:
    error_response = {
        "success": False,
        "message": "IPC backend requested but not available",
        "errorDetails": "KiCAD must be running with IPC API enabled. Enable at: Preferences > Plugins > Enable IPC API Server",
    }
    print(json.dumps(error_response))
    sys.exit(1)

IPC_ONLY = False
# Probe SWIG before importing any legacy handlers. On Windows pcbnew.py
# may exist while its native _pcbnew DLL cannot load. In auto mode a
# working fallback is also needed for sessions pinned to a file (#223).
try:
    logger.info("Importing pcbnew module (SWIG backend / fallback)...")
    import pcbnew  # type: ignore

    logger.info(f"Successfully imported pcbnew module from: {pcbnew.__file__}")
    # Deferred — GetBuildVersion() triggers 55-65 s wxApp init on macOS.
    # The _warmup handler pays this cost during startup (not on first tool call).
    if not USE_IPC_BACKEND:
        logger.warning("Using SWIG backend - changes require manual reload in KiCAD UI")
except ImportError as e:
    if USE_IPC_BACKEND:
        IPC_ONLY = True
        logger.info(f"SWIG unavailable ({e}), continuing with IPC only")
    else:
        logger.error(f"Failed to import pcbnew module: {e}")
        logger.error(f"Current sys.path: {sys.path}")

        # Platform-specific help message
        help_message = ""
        if sys.platform == "win32":
            help_message = """
Windows Troubleshooting:
1. Verify KiCAD is installed: C:\\Program Files\\KiCad\\9.0
2. Check PYTHONPATH environment variable points to:
   C:\\Program Files\\KiCad\\9.0\\lib\\python3\\dist-packages
3. Test with: "C:\\Program Files\\KiCad\\9.0\\bin\\python.exe" -c "import pcbnew"
4. Log file location: %USERPROFILE%\\.kicad-mcp\\logs\\kicad_interface-<pid>.log
   (one file per server process; open the newest one)
5. Run setup-windows.ps1 for automatic configuration
"""
        elif sys.platform == "darwin":
            help_message = """
macOS Troubleshooting:
1. Verify KiCAD is installed: /Applications/KiCad/KiCad.app or /Applications/KiCad.app
2. Check PYTHONPATH points to KiCAD's Python packages
3. Run: python3 -c "import pcbnew" to test
"""
        else:  # Linux
            help_message = """
Linux Troubleshooting:
1. Verify KiCAD is installed: apt list --installed | grep kicad
2. Check: /usr/lib/kicad/lib/python3/dist-packages exists
3. Test: python3 -c "import pcbnew"
"""

        logger.error(help_message)

        error_response = {
            "success": False,
            "message": "Failed to import pcbnew module - KiCAD Python API not found",
            "errorDetails": f"Error: {str(e)}\n\n{help_message}\n\nPython sys.path:\n{chr(10).join(sys.path)}",
        }
        print(json.dumps(error_response))
        sys.exit(1)
except Exception as e:
    logger.error(f"Unexpected error importing pcbnew: {e}")
    logger.error(traceback.format_exc())
    error_response = {
        "success": False,
        "message": "Error importing pcbnew module",
        "errorDetails": str(e),
    }
    print(json.dumps(error_response))
    sys.exit(1)

# The legacy handler bundle imports pcbnew, including the schematic mixin.
# IPC dispatch must be able to start without that bundle on KiCad 11.
from commands.board.origin import BoardOriginCommands
from commands.board.outline import TEXT_STYLES
from commands.net_color import set_color
from commands.schematic import SchematicLoadError, SchematicManager
from utils.geometry import requested_position

if IPC_ONLY:
    SchematicHandlersMixin = object  # type: ignore[misc,assignment]
else:
    try:
        logger.info("Importing command handlers...")
        from commands.add_library_symbol_property import add_library_symbol_property
        from commands.add_symbol_property import add_symbol_property
        from commands.backannotate_footprints import backannotate_footprints
        from commands.board import BoardCommands
        from commands.component import ComponentCommands
        from commands.connection_schematic import ConnectionManager
        from commands.datasheet_manager import DatasheetManager
        from commands.design_rules import DesignRuleCommands
        from commands.digikey import (
            digikey_check_library_availability,
            digikey_search_parts,
            digikey_test_connection,
        )
        from commands.eagle import EagleCommands
        from commands.export import ExportCommands
        from commands.find_duplicate_symbols import find_duplicate_symbols
        from commands.footprint import FootprintCreator
        from commands.freerouting import FreeroutingCommands
        from commands.gui_driver import GuiDriverCommands
        from commands.hierarchical_place import HierarchicalPlaceCommands
        from commands.jlcpcb import JLCPCBClient, test_jlcpcb_connection
        from commands.jlcpcb_parts import JLCPCBPartsManager
        from commands.library import (
            LibraryCommands,
        )
        from commands.library import LibraryManager as FootprintLibraryManager
        from commands.library_management import LibraryManagementCommands
        from commands.library_schematic import LibraryManager as SchematicLibraryManager
        from commands.library_symbol import SymbolLibraryCommands, SymbolLibraryManager
        from commands.library_tables import (
            list_library_table,
            remove_library_table_entry,
            set_library_table_uri,
        )
        from commands.net_copper import NetCopperCommands
        from commands.pcb_import import PcbImportCommands
        from commands.project import ProjectCommands
        from commands.routing import RoutingCommands
        from commands.schematic_batch import SchematicBatchCommands
        from commands.schematic_declutter import SchematicDeclutterCommands
        from commands.schematic_field_layout import SchematicFieldLayoutCommands
        from commands.schematic_handlers import SchematicHandlersMixin
        from commands.schematic_hierarchy import SchematicHierarchyCommands
        from commands.schematic_lint import SchematicLintCommands
        from commands.schematic_rectangles import (
            list_schematic_rectangles,
            set_schematic_rectangle,
        )
        from commands.set_symbol_pin_type import set_symbol_pin_type
        from commands.stackup import StackupCommands
        from commands.symbol_creator import SymbolCreator
        from commands.symbol_pins import SymbolPinCommands
        from commands.symbol_repair import SymbolRepairCommands
        from commands.symbol_schematic import SymbolSchematicCommands
        from commands.update_symbol_from_library import update_symbol_from_library
        from commands.validate_kicad_files import validate_schematic, validate_symbol_library
        from commands.variant_bom import export_variant_bom
        from commands.variant_components import get_component_variant, set_component_variant
        from commands.variant_registry import create_variant, list_variants
        from commands.via_summary import ViaSummaryCommands

        logger.info("Successfully imported all command handlers")
    except ImportError as e:
        logger.error(f"Failed to import command handlers: {e}")
        print(
            json.dumps(
                {
                    "success": False,
                    "message": "Failed to import command handlers",
                    "errorDetails": str(e),
                }
            )
        )
        sys.exit(1)


class KiCADInterface(SchematicHandlersMixin):
    """Main interface class to handle KiCAD operations"""

    def __init__(self) -> None:
        """Initialize the interface and command handlers"""
        self.board = None
        self.project_filename = None
        # On-disk signature (mtime_ns, sha256_hex) of self.board's file as of
        # last load or successful auto-save.  Used by _auto_save_board() to
        # detect external modifications and refuse to clobber them.
        self._board_disk_signature: Optional[Tuple[int, str]] = None
        self._last_auto_save_status: Optional[Dict[str, Any]] = None
        # Number of timestamped backups to keep in .mcp-backups/ per board file.
        self._auto_save_backup_keep = 20
        self.use_ipc = USE_IPC_BACKEND
        self.ipc_backend = ipc_backend
        self.ipc_board_api = None
        # Session backend pin (issue #223): once a project is loaded, every
        # board command runs on the backend that owns that load ("swig" or
        # "ipc") until the project is closed or reopened. None = no project
        # loaded yet; commands then follow connectivity-based routing.
        self.session_backend: Optional[str] = None
        self.session_board_path: Optional[str] = None

        if self.use_ipc:
            logger.info("Initializing with IPC backend (real-time UI sync enabled)")
            try:
                self.ipc_board_api = self.ipc_backend.get_board()
                logger.info("✓ Got IPC board API")
            except Exception as e:
                logger.warning(f"Could not get IPC board API: {e}")
        else:
            logger.info("Initializing with SWIG backend")

        self.board_origin_commands = BoardOriginCommands()
        if IPC_ONLY:
            self.command_routes = dict(
                _warmup=self._handle_warmup,
                get_backend_info=self._handle_get_backend_info,
                suggest_placement=self._ipc_suggest_placement,
                set_board_origin=self.board_origin_commands.set_board_origin,
                get_board_origin=self.board_origin_commands.get_board_origin,
                set_net_color=self._set_net_color,
                get_component_list=self._ipc_get_component_list,
                edit_component=self._ipc_edit_component,
                get_component_pads=self._ipc_get_component_pads,
                route_differential_pair=self._ipc_route_differential_pair,
            )
            for name in self.OUTLINE_COMMANDS:
                self.command_routes[name] = getattr(self, self.IPC_CAPABLE_COMMANDS[name])
            return

        logger.info("Initializing command handlers...")

        # Initialize footprint library manager
        self.footprint_library = FootprintLibraryManager()

        # Initialize command handlers
        self.project_commands = ProjectCommands(self.board)
        self.board_commands = BoardCommands(self.board)
        self.component_commands = ComponentCommands(self.board, self.footprint_library)
        self.net_copper_commands = NetCopperCommands(self.board)
        self.routing_commands = RoutingCommands(self.board)
        self.stackup_commands = StackupCommands(self.board, self)
        self.via_summary_commands = ViaSummaryCommands(self.board)
        self.freerouting_commands = FreeroutingCommands(
            self.board, on_board_saved=self._note_own_board_save
        )
        self.eagle_commands = EagleCommands()
        self.symbol_schematic_commands = SymbolSchematicCommands()
        self.library_management_commands = LibraryManagementCommands()
        self.pcb_import_commands = PcbImportCommands()
        self.design_rule_commands = DesignRuleCommands(self.board)
        self.export_commands = ExportCommands(self.board)
        self.hierarchical_place_commands = HierarchicalPlaceCommands()
        # GUI-driver channel (chrome, not design): socket client for the
        # in-KiCad helper plugin (gui_driver_plugin/) + the Linux AT-SPI shim.
        # Independent of kipy/SWIG — never touches board objects.
        self.gui_driver_commands = GuiDriverCommands(self)
        self.library_commands = LibraryCommands(self.footprint_library)
        self._current_project_path: Optional[Path] = None  # set when boardPath is known
        # Set when a command's boardPath switched the session to another board (#519).
        self._board_switch_note: Optional[Dict[str, Any]] = None

        # Initialize symbol library manager (for searching local KiCad symbol libraries)
        self.symbol_library_commands = SymbolLibraryCommands()

        # Symbol pin discovery commands (read-only pin lookup from symbol libraries)
        self.symbol_pin_commands = SymbolPinCommands()
        self.symbol_repair_commands = SymbolRepairCommands()
        # Schematic hierarchy commands (insert sheets, scaffold sub-sheets)
        self.hierarchy_commands = SchematicHierarchyCommands(self)
        # Schematic field placement / layout-check commands
        self.field_layout_commands = SchematicFieldLayoutCommands()
        self.schematic_lint_commands = SchematicLintCommands()
        # Schematic label declutter (re-orient overlapping labels)
        self.declutter_commands = SchematicDeclutterCommands()
        # Batch schematic authoring commands (need an interface back-reference for the
        # single-item add/edit/get handlers, footprint library, and sub-sheet fixer)
        self.batch_commands = SchematicBatchCommands(self)

        # Initialize JLCPCB API integration
        self.jlcpcb_client = JLCPCBClient()  # Official API (requires auth)
        from commands.jlcsearch import JLCSearchClient

        self.jlcsearch_client = JLCSearchClient()  # Public API (no auth required)
        self.jlcpcb_parts = JLCPCBPartsManager()

        # Schematic-related classes don't need board reference
        # as they operate directly on schematic files

        # Command routing dictionary
        self.command_routes = {
            # Project commands
            "create_project": self._handle_create_project,
            "open_project": self._handle_open_project,
            "close_project": self._handle_close_project,
            "save_project": self._handle_save_project,
            "open_board": self._handle_open_board,
            "reload_board": self._handle_reload_board,
            "save_board": self._handle_save_board,
            "save_as": self._handle_save_as,
            "is_dirty": self._handle_is_dirty,
            "discard_or_reload": self._handle_discard_or_reload,
            "snapshot_project": self._handle_snapshot_project,
            "get_project_info": self.project_commands.get_project_info,
            # Board commands
            "set_board_size": self.board_commands.set_board_size,
            "set_board_origin": self.board_origin_commands.set_board_origin,
            "get_board_origin": self.board_origin_commands.get_board_origin,
            "add_layer": self.board_commands.add_layer,
            "set_active_layer": self.board_commands.set_active_layer,
            "get_board_info": self.board_commands.get_board_info,
            "get_layer_list": self.board_commands.get_layer_list,
            "get_board_2d_view": self.board_commands.get_board_2d_view,
            "get_board_extents": self.board_commands.get_board_extents,
            "add_board_outline": self.board_commands.add_board_outline,
            "clear_board_outline": self.board_commands.clear_board_outline,
            "replace_board_outline": self.board_commands.replace_board_outline,
            "list_graphics": self.board_commands.list_graphics,
            "delete_graphic": self.board_commands.delete_graphic,
            "update_graphic": self.board_commands.update_graphic,
            "add_mounting_hole": self.board_commands.add_mounting_hole,
            "hierarchical_place": self.hierarchical_place_commands.hierarchical_place,
            "add_text": self.board_commands.add_text,
            "add_board_text": self.board_commands.add_text,  # Alias for TypeScript tool
            # Component commands
            "route_pad_to_pad": self.routing_commands.route_pad_to_pad,
            "place_component": self._handle_place_component,
            "move_component": self.component_commands.move_component,
            "batch_move_components": self._handle_batch_move_components,
            "rotate_component": self.component_commands.rotate_component,
            "delete_component": self.component_commands.delete_component,
            "group_components": self.component_commands.group_components,
            "edit_component": self.component_commands.edit_component,
            "get_component_properties": self.component_commands.get_component_properties,
            "get_component_list": self.component_commands.get_component_list,
            "get_component_geometry": self.component_commands.get_component_geometry,
            "find_component": self.component_commands.find_component,
            "get_component_pads": self.component_commands.get_component_pads,
            "get_pads": self.component_commands.get_pads,
            "get_net_pads": self.component_commands.get_net_pads,
            "get_pad_position": self.component_commands.get_pad_position,
            "get_ratsnest": self.component_commands.get_ratsnest,
            "estimate_airwire_lengths": self.component_commands.estimate_airwire_lengths,
            "check_placement_clearance": self.component_commands.check_placement_clearance,
            "move_footprint_text": self.component_commands.move_footprint_text,
            "place_component_array": self.component_commands.place_component_array,
            "align_components": self.component_commands.align_components,
            "check_courtyard_overlaps": self.component_commands.check_courtyard_overlaps,
            "suggest_placement": self.component_commands.suggest_placement,
            "duplicate_component": self.component_commands.duplicate_component,
            "set_footprint_type": self.component_commands.set_footprint_type,
            # Routing commands
            "add_net": self.routing_commands.add_net,
            "route_trace": self.routing_commands.route_trace,
            "route_arc_trace": self.routing_commands.route_arc_trace,
            "add_via": self.routing_commands.add_via,
            "delete_trace": self.routing_commands.delete_trace,
            "query_traces": self.routing_commands.query_traces,
            "summarize_net_copper": self.net_copper_commands.summarize_net_copper,
            "query_zones": self.routing_commands.query_zones,
            "get_stackup": self.stackup_commands.get_stackup,
            "summarize_vias": self.via_summary_commands.summarize_vias,
            "set_stackup_layer": self.stackup_commands.set_stackup_layer,
            "add_gnd_stitching_vias": self.routing_commands.add_gnd_stitching_vias,
            "modify_trace": self.routing_commands.modify_trace,
            "copy_routing_pattern": self.routing_commands.copy_routing_pattern,
            "get_nets_list": self.routing_commands.get_nets_list,
            "create_netclass": self.routing_commands.create_netclass,
            "set_net_color": self._set_net_color,
            "add_copper_pour": self.routing_commands.add_copper_pour,
            "add_copper_keepout": self._ipc_add_copper_keepout,
            "route_differential_pair": self.routing_commands.route_differential_pair,
            "refill_zones": self._handle_refill_zones,
            # Design rule commands
            "set_design_rules": self.design_rule_commands.set_design_rules,
            "get_design_rules": self.design_rule_commands.get_design_rules,
            "run_drc": self.design_rule_commands.run_drc,
            "get_drc_violations": self.design_rule_commands.get_drc_violations,
            "assign_net_to_class": self.design_rule_commands.assign_net_to_class,
            "check_clearance": self.design_rule_commands.check_clearance,
            "audit_via_nets": self.design_rule_commands.audit_via_nets,
            "set_layer_constraints": self.design_rule_commands.set_layer_constraints,
            "set_voltage_clearance_rules": self.design_rule_commands.set_voltage_clearance_rules,
            # GUI-driver channel (in-process wx helper over a localhost socket;
            # generic scriptable surface, destructive names are advisory-flagged
            # with a "⚠ " prefix — never gated). See commands/gui_driver.py.
            "install_gui_driver": self.gui_driver_commands.install_gui_driver,
            "uninstall_gui_driver": self.gui_driver_commands.uninstall_gui_driver,
            "kicad_gui_tree": self.gui_driver_commands.kicad_gui_tree,
            "kicad_gui_click": self.gui_driver_commands.kicad_gui_click,
            "kicad_run_action_plugin": self.gui_driver_commands.kicad_run_action_plugin,
            "kicad_gui_wait_for": self.gui_driver_commands.kicad_gui_wait_for,
            "kicad_gui_screenshot": self.gui_driver_commands.kicad_gui_screenshot,
            # GUI playbooks (thin wrappers over the generic surface)
            "kicad_pcb_snapshot": self.gui_driver_commands.kicad_pcb_snapshot,
            "kicad_reload_and_open_plugin": self.gui_driver_commands.kicad_reload_and_open_plugin,
            "kicad_run_drc": self.gui_driver_commands.kicad_run_drc,
            # Backend B: AT-SPI (Linux zero-in-KiCad fast-path)
            "kicad_gui_tree_atspi": self.gui_driver_commands.kicad_gui_tree_atspi,
            "kicad_gui_click_atspi": self.gui_driver_commands.kicad_gui_click_atspi,
            # Export commands
            "export_gerber": self.export_commands.export_gerber,
            "export_pdf": self.export_commands.export_pdf,
            "export_svg": self.export_commands.export_svg,
            "export_3d": self.export_commands.export_3d,
            "export_bom": self.export_commands.export_bom,
            # Library commands (footprint management)
            "list_libraries": self.library_commands.list_libraries,
            "search_footprints": self.library_commands.search_footprints,
            "list_library_footprints": self.library_commands.list_library_footprints,
            "get_footprint_info": self.library_commands.get_footprint_info,
            # Symbol library commands (local KiCad symbol library search)
            "list_symbol_libraries": self.symbol_library_commands.list_symbol_libraries,
            "search_symbols": self.symbol_library_commands.search_symbols,
            "list_library_symbols": self.symbol_library_commands.list_library_symbols,
            "get_symbol_info": self.symbol_library_commands.get_symbol_info,
            # Symbol pin discovery commands (read pins straight from symbol libraries)
            "list_symbol_pins": self.symbol_pin_commands.list_symbol_pins,
            "batch_list_symbol_pins": self.symbol_pin_commands.batch_list_symbol_pins,
            "set_symbol_pin_type": set_symbol_pin_type,
            "find_duplicate_symbols": find_duplicate_symbols,
            "repair_flat_symbols": self.symbol_repair_commands.repair_flat_symbols,
            # Schematic hierarchy commands (sheet insertion + subsheet scaffolding)
            "add_hierarchical_sheet": self.hierarchy_commands.add_hierarchical_sheet,
            "remove_hierarchical_sheet": self.hierarchy_commands.remove_hierarchical_sheet,
            "set_sheet_property": self.hierarchy_commands.set_sheet_property,
            "get_sheet_properties": self.hierarchy_commands.get_sheet_properties,
            "create_hierarchical_subsheet": self.hierarchy_commands.create_hierarchical_subsheet,
            # Schematic field placement commands
            "set_schematic_property_position": self.field_layout_commands.set_schematic_property_position,
            "batch_set_schematic_property_positions": self.field_layout_commands.batch_set_schematic_property_positions,
            "autoplace_schematic_fields": self.field_layout_commands.autoplace_schematic_fields,
            "lint_schematic_cosmetic": self.schematic_lint_commands.lint_schematic_cosmetic,
            "suggest_schematic_declutter": self.declutter_commands.suggest_schematic_declutter,
            # Batch schematic authoring commands
            "batch_add_components": self.batch_commands.batch_add_components,
            "batch_edit_schematic_components": self.batch_commands.batch_edit_schematic_components,
            "replace_schematic_component": self.batch_commands.replace_schematic_component,
            "batch_add_no_connects": self.batch_commands.batch_add_no_connects,
            "batch_connect": self.batch_commands.batch_connect,
            "batch_add_and_connect": self.batch_commands.batch_add_and_connect,
            "update_symbol_from_library": update_symbol_from_library,
            "add_library_symbol_property": add_library_symbol_property,
            # Assembly variants operate on the supplied files, not the loaded board.
            "list_variants": list_variants,
            "create_variant": create_variant,
            "get_component_variant": get_component_variant,
            "set_component_variant": set_component_variant,
            "export_variant_bom": export_variant_bom,
            # JLCPCB API commands (complete parts catalog via API)
            "download_jlcpcb_database": self._handle_download_jlcpcb_database,
            "search_jlcpcb_parts": self._handle_search_jlcpcb_parts,
            "get_jlcpcb_part": self._handle_get_jlcpcb_part,
            "get_jlcpcb_database_stats": self._handle_get_jlcpcb_database_stats,
            "suggest_jlcpcb_alternatives": self._handle_suggest_jlcpcb_alternatives,
            # Digi-Key API commands (credentials come from the environment only)
            "digikey_test_connection": digikey_test_connection,
            "digikey_search_parts": digikey_search_parts,
            "digikey_check_library_availability": digikey_check_library_availability,
            # Datasheet commands
            "enrich_datasheets": self._handle_enrich_datasheets,
            "get_datasheet_url": self._handle_get_datasheet_url,
            # Schematic commands
            "create_schematic": self._handle_create_schematic,
            "load_schematic": self._handle_load_schematic,
            "add_schematic_component": self._handle_add_schematic_component,
            "delete_schematic_component": self._handle_delete_schematic_component,
            "edit_schematic_component": self._handle_edit_schematic_component,
            "set_schematic_component_property": self._handle_set_schematic_component_property,
            "remove_schematic_component_property": self._handle_remove_schematic_component_property,
            "get_schematic_component": self._handle_get_schematic_component,
            "add_schematic_wire": self._handle_add_schematic_wire,
            "add_schematic_net_label": self._handle_add_schematic_net_label,
            "add_no_connect": self._handle_add_no_connect,
            "connect_to_net": self._handle_connect_to_net,
            "connect_passthrough": self._handle_connect_passthrough,
            "get_schematic_pin_locations": self._handle_get_schematic_pin_locations,
            "get_net_connections": self._handle_get_net_connections,
            "get_wire_connections": self._handle_get_wire_connections,
            "get_net_at_point": self._handle_get_net_at_point,
            "run_erc": self._handle_run_erc,
            "export_netlist": self._handle_export_netlist,
            "export_gerbers": self._handle_export_gerbers,
            "export_drill": self._handle_export_drill,
            "export_ipc2581": self._handle_export_ipc2581,
            "export_odb": self._handle_export_odb,
            "export_ipcd356": self._handle_export_ipcd356,
            "export_gencad": self._handle_export_gencad,
            "export_pos": self._handle_export_pos,
            "export_pcb_pdf": self._handle_export_pcb_pdf,
            "export_pcb_svg": self._handle_export_pcb_svg,
            "export_pcb_dxf": self._handle_export_pcb_dxf,
            "export_gerber_single": self._handle_export_gerber_single,
            "export_3d_cli": self._handle_export_3d_cli,
            "export_sch_bom": self._handle_export_sch_bom,
            "export_sch_pdf": self._handle_export_sch_pdf,
            "export_sch_svg": self._handle_export_sch_svg,
            "export_sch_dxf": self._handle_export_sch_dxf,
            "export_sch_hpgl": self._handle_export_sch_hpgl,
            "export_sch_ps": self._handle_export_sch_ps,
            "export_sch_python_bom": self._handle_export_sch_python_bom,
            "generate_netlist": self._handle_generate_netlist,
            "sync_schematic_to_board": self._handle_sync_schematic_to_board,
            "backannotate_footprints": backannotate_footprints,
            "create_board_from_schematic": self._handle_create_board_from_schematic,
            "list_schematic_libraries": self._handle_list_schematic_libraries,
            "get_schematic_view": self._handle_get_schematic_view,
            "list_schematic_components": self._handle_list_schematic_components,
            "list_schematic_nets": self._handle_list_schematic_nets,
            "list_schematic_wires": self._handle_list_schematic_wires,
            "list_schematic_labels": self._handle_list_schematic_labels,
            "move_schematic_component": self._handle_move_schematic_component,
            "rotate_schematic_component": self._handle_rotate_schematic_component,
            "annotate_schematic": self._handle_annotate_schematic,
            "delete_schematic_wire": self._handle_delete_schematic_wire,
            "delete_schematic_net_label": self._handle_delete_schematic_net_label,
            "move_schematic_net_label": self._handle_move_schematic_net_label,
            "export_schematic_pdf": self._handle_export_schematic_pdf,
            "export_schematic_svg": self._handle_export_schematic_svg,
            # Schematic analysis tools (read-only)
            "get_schematic_view_region": self._handle_get_schematic_view_region,
            "find_overlapping_elements": self._handle_find_overlapping_elements,
            "check_schematic_legibility": self._handle_check_schematic_legibility,
            "get_elements_in_region": self._handle_get_elements_in_region,
            "find_wires_crossing_symbols": self._handle_find_wires_crossing_symbols,
            "find_orphaned_wires": self._handle_find_orphaned_wires,
            "list_floating_labels": self._handle_list_floating_labels,
            "snap_to_grid": self._handle_snap_to_grid,
            "lint_offgrid": self._handle_lint_offgrid,
            "add_schematic_hierarchical_label": self._handle_add_schematic_hierarchical_label,
            "add_schematic_text": self._handle_add_schematic_text,
            "list_schematic_texts": self._handle_list_schematic_texts,
            "set_schematic_paper": self._handle_set_schematic_paper,
            "list_schematic_rectangles": list_schematic_rectangles,
            "set_schematic_rectangle": set_schematic_rectangle,
            "add_sheet_pin": self._handle_add_sheet_pin,
            "import_svg_logo": self._handle_import_svg_logo,
            # UI/Process management commands
            "get_backend_state": self._handle_get_backend_state,
            "check_kicad_ui": self._handle_check_kicad_ui,
            "launch_kicad_ui": self._handle_launch_kicad_ui,
            # Internal warm-up (pays wxApp init cost during startup)
            "_warmup": self._handle_warmup,
            # IPC-specific commands (real-time operations)
            "get_backend_info": self._handle_get_backend_info,
            "ipc_add_track": self._handle_ipc_add_track,
            "ipc_add_via": self._handle_ipc_add_via,
            "ipc_add_text": self._handle_ipc_add_text,
            "ipc_list_components": self._handle_ipc_list_components,
            "ipc_get_tracks": self._handle_ipc_get_tracks,
            "ipc_get_vias": self._handle_ipc_get_vias,
            "ipc_save_board": self._handle_ipc_save_board,
            # Footprint commands
            "create_footprint": self._handle_create_footprint,
            "create_footprint_from_image": self._handle_create_footprint_from_image,
            "edit_footprint_pad": self._handle_edit_footprint_pad,
            "add_footprint_3d_model": self._handle_add_footprint_3d_model,
            "add_component_3d_model": self._handle_add_component_3d_model,
            "import_3d_model": self._handle_import_3d_model,
            "list_footprint_libraries": self._handle_list_footprint_libraries,
            "register_footprint_library": self._handle_register_footprint_library,
            # Symbol creator commands
            "create_symbol": self._handle_create_symbol,
            "delete_symbol": self._handle_delete_symbol,
            "list_symbols_in_library": self._handle_list_symbols_in_library,
            "register_symbol_library": self._handle_register_symbol_library,
            "add_symbol_property": add_symbol_property,
            # File validation (structure scan + kicad-cli confirmation)
            "validate_schematic": validate_schematic,
            "validate_symbol_library": validate_symbol_library,
            # Library table maintenance (sym-lib-table / fp-lib-table)
            "list_library_table": list_library_table,
            "remove_library_table_entry": remove_library_table_entry,
            "set_library_table_uri": set_library_table_uri,
            # Freerouting autoroute commands
            "autoroute": self.freerouting_commands.autoroute,
            "export_dsn": self.freerouting_commands.export_dsn,
            "import_ses": self.freerouting_commands.import_ses,
            "check_freerouting": self.freerouting_commands.check_freerouting,
            # Eagle import commands
            "import_eagle_project": self.eagle_commands.import_eagle_project,
            # Schematic migration
            "replace_instance_lib_ids": self.symbol_schematic_commands.replace_instance_lib_ids,
            # Library management (deletion stays with the existing delete_symbol tool)
            "import_symbol": self.library_management_commands.import_symbol,
            "export_symbol": self.library_management_commands.export_symbol,
            "rename_symbol": self.library_management_commands.rename_symbol,
            # Vendor PCB import (kicad-cli pcb import wrapper)
            "import_pcb": self.pcb_import_commands.import_pcb,
        }

        logger.info(f"KiCAD interface initialized (backend: {'IPC' if self.use_ipc else 'SWIG'})")

    # Commands that can be handled via IPC for real-time updates
    OUTLINE_COMMANDS = {
        "add_board_outline",
        "replace_board_outline",
        "clear_board_outline",
        "list_graphics",
        "update_graphic",
        "delete_graphic",
        "add_mounting_hole",
        "add_text",
        "add_board_text",
    }

    IPC_CAPABLE_COMMANDS = {
        "get_ratsnest": "_ipc_get_ratsnest",
        "estimate_airwire_lengths": "_ipc_get_ratsnest",
        # Routing commands
        "route_trace": "_ipc_route_trace",
        "route_differential_pair": "_ipc_route_differential_pair",
        "route_arc_trace": "_ipc_route_arc_trace",
        "route_pad_to_pad": "_ipc_route_pad_to_pad",
        "add_via": "_ipc_add_via",
        "add_net": "_ipc_add_net",
        "create_netclass": "_ipc_create_netclass",
        "set_design_rules": "_ipc_set_design_rules",
        "modify_trace": "_ipc_modify_trace",
        "delete_trace": "_ipc_delete_trace",
        "query_traces": "_ipc_query_traces",
        "copy_routing_pattern": "_ipc_copy_routing_pattern",
        "get_nets_list": "_ipc_get_nets_list",
        # Read-only board analysis
        "summarize_vias": "_ipc_summarize_vias",
        "summarize_net_copper": "_ipc_summarize_net_copper",
        "get_design_rules": "_ipc_get_design_rules",
        "get_drc_violations": "_ipc_get_drc_violations",
        "run_drc": "_ipc_run_drc",
        "export_gerber": "_ipc_export_gerber",
        "export_pdf": "_ipc_export_pdf",
        "export_svg": "_ipc_export_svg",
        "check_courtyard_overlaps": "_ipc_check_courtyard_overlaps",
        "check_clearance": "_ipc_check_clearance",
        # Zone commands
        "query_zones": "_ipc_query_zones",
        "add_copper_pour": "_ipc_add_copper_pour",
        "add_copper_keepout": "_ipc_add_copper_keepout",
        "refill_zones": "_ipc_refill_zones",
        # Board commands
        "add_text": "_ipc_add_text",
        "add_board_text": "_ipc_add_text",
        "set_board_size": "_ipc_set_board_size",
        "get_board_info": "_ipc_get_board_info",
        "get_board_extents": "_ipc_get_board_extents",
        "get_board_2d_view": "_ipc_get_board_2d_view",
        "add_board_outline": "_ipc_add_board_outline",
        "delete_graphic": "_ipc_delete_graphic",
        "update_graphic": "_ipc_update_graphic",
        "list_graphics": "_ipc_list_graphics",
        "replace_board_outline": "_ipc_replace_board_outline",
        "clear_board_outline": "_ipc_clear_board_outline",
        "add_mounting_hole": "_ipc_add_mounting_hole",
        "get_layer_list": "_ipc_get_layer_list",
        "get_stackup": "_ipc_get_stackup",
        "set_active_layer": "_ipc_set_active_layer",
        "set_board_origin": "_ipc_set_board_origin",
        "get_board_origin": "_ipc_get_board_origin",
        "export_3d": "_ipc_export_3d",
        "export_dsn": "_ipc_export_dsn",
        # Component commands
        "place_component": "_ipc_place_component",
        "batch_move_components": "_ipc_batch_move_components",
        "move_component": "_ipc_move_component",
        "suggest_placement": "_ipc_suggest_placement",
        "rotate_component": "_ipc_rotate_component",
        "align_components": "_ipc_align_components",
        "group_components": "_ipc_group_components",
        "move_footprint_text": "_ipc_move_footprint_text",
        "edit_component": "_ipc_edit_component",
        "delete_component": "_ipc_delete_component",
        "get_component_list": "_ipc_get_component_list",
        "get_component_geometry": "_ipc_get_component_geometry",
        "get_component_properties": "_ipc_get_component_properties",
        "find_component": "_ipc_find_component",
        "get_component_pads": "_ipc_get_component_pads",
        "check_placement_clearance": "_ipc_check_placement_clearance",
        "duplicate_component": "_ipc_duplicate_component",
        "place_component_array": "_ipc_place_component_array",
        "get_net_pads": "_ipc_get_net_pads",
        "get_pad_position": "_ipc_get_pad_position",
        "get_pads": "_ipc_get_pads",
        "set_footprint_type": "_ipc_set_footprint_type",
        "add_component_3d_model": "_ipc_add_component_3d_model",
        "export_bom": "_ipc_export_bom",
        # Save command
        "save_project": "_ipc_save_project",
    }

    # IPC-capable commands that only read. Every other one counts as an edit, so a
    # new command gets the stricter check of _refuse_if_live_board_unavailable.
    _IPC_BOARD_READS = {
        "check_courtyard_overlaps",
        "check_clearance",
        "check_placement_clearance",
        "estimate_airwire_lengths",
        "export_3d",
        "export_dsn",
        "export_bom",
        "export_gerber",
        "export_pdf",
        "export_svg",
        "find_component",
        "get_board_2d_view",
        "get_board_extents",
        "get_board_info",
        "get_board_origin",
        "get_component_geometry",
        "get_component_list",
        "get_component_pads",
        "get_component_properties",
        "get_design_rules",
        "get_drc_violations",
        "get_layer_list",
        "get_net_pads",
        "get_nets_list",
        "get_pad_position",
        "get_pads",
        "get_ratsnest",
        "get_stackup",
        "list_graphics",
        "query_traces",
        "query_zones",
        "run_drc",
        "summarize_net_copper",
        "summarize_vias",
    }

    # IPC handlers that rewrite whole footprints with UpdateItems, which loses
    # footprint data inside KiCad (#569). Their replies carry a warning.
    IPC_FOOTPRINT_UPDATE_COMMANDS = {
        "suggest_placement",
        "move_component",
        "batch_move_components",
        "rotate_component",
        "align_components",
        "set_footprint_type",
        "add_component_3d_model",
    }

    # Commands that are implemented by the explicit IPC command handlers in
    # command_routes, rather than by the generic IPC_CAPABLE_COMMANDS fast path.
    IPC_DIRECT_COMMANDS = {
        "ipc_add_track",
        "ipc_add_via",
        "ipc_add_text",
        "ipc_list_components",
        "ipc_get_tracks",
        "ipc_get_vias",
        "ipc_save_board",
    }

    # File-answerable READ commands eligible for SWIG/file fallback: when their IPC
    # handler reports that the live KiCad has no document open (``_no_open_document``),
    # the dispatcher re-serves them from the on-disk .kicad_pcb via SWIG instead of
    # surfacing a misleading "not found" or a false-success zeroed payload. Extend this
    # set by having the corresponding _ipc_* handler emit ``_no_open_document`` on the
    # no-board condition.
    FILE_ANSWERABLE_READS = {
        "get_component_geometry",
        "get_net_pads",
        "get_ratsnest",
        "estimate_airwire_lengths",
        "get_pad_position",
        "get_pads",
        "get_layer_list",
        "get_stackup",
        "get_board_info",
        "get_board_2d_view",
        "get_board_extents",
        "find_component",
        "check_placement_clearance",
        "get_component_properties",
        "export_bom",
        "get_component_pads",
        "export_gerber",
        "export_pdf",
        "export_svg",
        "query_zones",
        # Not reads, but answered from the file the same way when KiCad does not
        # hold the board: the file path edits the .kicad_pcb directly.
        "set_board_origin",
        "get_board_origin",
        "summarize_vias",
        "summarize_net_copper",
        "get_design_rules",
        "get_drc_violations",
        "run_drc",
        "export_3d",
        "export_dsn",
        "check_courtyard_overlaps",
        "check_clearance",
    }

    def _warn_footprint_update_loss(
        self, command: str, params: Dict[str, Any], result: Dict[str, Any]
    ) -> None:
        """Add the #569 warning to a successful IPC reply that rewrote footprints."""
        if command not in self.IPC_FOOTPRINT_UPDATE_COMMANDS or not result.get("success"):
            return
        from kicad_api.ipc_backend import footprint_update_loss_warning

        if command == "suggest_placement":
            if not result.get("applied"):
                return
            references = list(result["proposals"])
        elif command == "add_component_3d_model":
            references = [
                str(d.get("reference", ""))
                for d in result.get("details") or []
                if isinstance(d, dict) and d.get("added")
            ]
        elif command == "batch_move_components":
            references = [row["reference"] for row in result.get("moved", [])]
        else:
            reference = params.get("reference", params.get("componentId", ""))
            references = [str(reference)] if reference else []
        if command == "align_components":
            references = result.get("updatedReferences", [])
            if not references:
                return
        backend = getattr(self, "ipc_backend", None)
        version = None
        if backend is not None and hasattr(backend, "running_kicad_version"):
            version = backend.running_kicad_version()
        warning = footprint_update_loss_warning(version, references)
        if warning:
            if command == "batch_move_components" and params.get("save") is True:
                warning = (
                    "IPC footprint rewrites may lose pad fabrication attributes and stroke "
                    "styles (#569). A save was requested; check the board file and editor."
                )
            result.setdefault("warnings", []).append(warning)

    @staticmethod
    def _normalize_board_path(path: Any) -> Optional[str]:
        """Normalize a board file path for cross-backend comparison."""
        if not path:
            return None
        return os.path.normcase(str(Path(str(path)).resolve()))

    def _ipc_board_path_matches(self, path: Any) -> bool:
        """True when the live KiCad GUI has the same .kicad_pcb open as `path`."""
        target = self._normalize_board_path(path)
        if not target:
            return False
        backend = getattr(self, "ipc_backend", None)
        if not backend:
            return False
        try:
            open_path = backend.get_open_board_path()
        except Exception as e:
            logger.debug(f"Could not compare IPC board path: {e}")
            return False
        return self._normalize_board_path(open_path) == target

    def _ipc_has_open_board(self) -> bool:
        """True only when the live KiCad GUI confirms a .kicad_pcb is open.

        Returns False when no document is open OR when the running KiCad cannot answer
        GetOpenDocuments (older/limited kiapi — the "no handler available for
        GetOpenDocuments" case). In both situations IPC cannot reliably serve a board
        read, so file-answerable reads should be served from the SWIG/file backend.
        """
        backend = getattr(self, "ipc_backend", None)
        if not backend:
            return False
        try:
            return backend.get_open_board_path() is not None
        except Exception as e:  # pragma: no cover - defensive
            logger.debug(f"_ipc_has_open_board probe failed: {e}")
            return False

    def _pin_session_backend(self, board_path: Any) -> None:
        """Pin the loaded project's lifecycle to one backend (issue #223).

        Called after a successful create_project/open_project. Pins "ipc" only
        when the live GUI provably has the SAME board open; otherwise "swig".
        Once pinned to "swig", the session never silently upgrades to IPC —
        the GUI's in-memory board may be stale relative to our edits, so an
        IPC save could clobber them (the exact lost-edits bug in #223).
        """
        previous = (
            getattr(self, "session_backend", None),
            getattr(self, "session_board_path", None),
        )
        self.session_board_path = self._normalize_board_path(board_path)
        # Give IPC a chance even if the startup probe ran before the GUI did.
        self._try_enable_ipc_backend()
        backend = getattr(self, "ipc_backend", None)
        if (
            self.use_ipc
            and backend
            and backend.is_connected()
            and self._ipc_board_path_matches(self.session_board_path)
        ):
            self.session_backend = "ipc"
            self._refresh_ipc_board_api()
        elif (
            previous == ("ipc", self.session_board_path)
            and not self._ipc_session_alive()
            and self._pinned_board_locked()
            and KiCADProcessManager.is_running()
        ):
            # Reopened while KiCad holds this board but does not answer: moving to
            # the file here would let the next edit land underneath the editor.
            self.session_backend = "ipc"
        else:
            self.session_backend = "swig"
        logger.info(
            "Session backend pinned to %s for %s", self.session_backend, self.session_board_path
        )

    def _session_allows_ipc(self) -> bool:
        """Whether the session pin permits routing board commands over IPC."""
        return getattr(self, "session_backend", None) != "swig"

    def _ipc_owns_live_board(self, board_path: Optional[str] = None) -> bool:
        """Whether the board open in KiCad is the one this session edits over IPC (#606).

        True when the session is pinned to IPC, or when IPC is connected and KiCad
        has ``board_path`` open (default: the loaded board, else any board).
        """
        session = getattr(self, "session_backend", None)
        pinned_path = getattr(self, "session_board_path", None)
        if session == "ipc":
            path = board_path or pinned_path
            return bool(path) and self._normalize_board_path(path) == self._normalize_board_path(
                pinned_path
            )
        if session == "swig" or not (getattr(self, "use_ipc", False) and self._ipc_session_alive()):
            return False
        path = board_path or self._current_board_path()
        return self._ipc_board_path_matches(path) if path else self._ipc_has_open_board()

    def _ipc_session_alive(self) -> bool:
        backend = getattr(self, "ipc_backend", None)
        return bool(backend and backend.is_connected())

    def _connect_ipc_if_kicad_started(self) -> None:
        """Connect IPC if KiCad started after the server, unless the session is pinned to SWIG."""
        if self._session_allows_ipc() and not (
            getattr(self, "use_ipc", False) and self._ipc_session_alive()
        ):
            self._try_enable_ipc_backend()

    def _downgrade_session_to_swig(self) -> None:
        """Fall back to SWIG when an IPC-pinned session loses its connection.

        Reloads the board from disk so SWIG operates on the last-saved state
        rather than a stale pre-IPC copy.
        """
        logger.warning(
            "IPC connection lost for the pinned session; falling back to SWIG " "for %s",
            self.session_board_path,
        )
        path = self.session_board_path
        if path and Path(path).exists():
            recovered = self._safe_load_board(path)
            if recovered is not None:
                self.board = recovered
                project_commands = getattr(self, "project_commands", None)
                if project_commands is not None:
                    project_commands.board = recovered
                self._update_command_handlers()
                self._record_board_signature()
            else:
                logger.error(
                    "Downgrade to SWIG could not reload the board from %s — "
                    "clearing the stale SWIG fallback",
                    path,
                )
                self._clear_swig_board_state()
        elif path:
            logger.warning("Downgrade to SWIG: board file is no longer accessible at %s", path)
            self._clear_swig_board_state()
        else:
            self._clear_swig_board_state()
        self.session_backend = "swig"
        self.ipc_board_api = None

    def _pinned_board_locked(self) -> bool:
        """Whether KiCad's lock file for the pinned board exists (it is open, or KiCad crashed)."""
        path = getattr(self, "session_board_path", None)
        if not path:
            return False
        board = Path(path)
        return board.with_name(f"~{board.name}.lck").exists()

    def _kicad_closed_pinned_board(self) -> bool:
        """Whether the pinned board is certainly no longer open in KiCad.

        A lost connection does not show that: KiCad also stops answering while it is
        busy or shows a dialog. Process detection alone can miss a KiCad in a sandbox
        or on another machine, so the lock file has to be gone too.
        """
        return not KiCADProcessManager.is_running() and not self._pinned_board_locked()

    def _refuse_if_live_board_unavailable(self, command: str) -> Optional[Dict[str, Any]]:
        """Stop a command of an IPC-pinned session that cannot reach the board KiCad holds.

        Without this, an edit made while KiCad was busy went to the file under the open
        editor, reported success, and was lost at KiCad's next save. The session moves to
        the file only once KiCad has closed the board. An edit also needs KiCad to have
        the pinned board open, not another one.
        """
        pinned = getattr(self, "session_backend", None) == "ipc"
        placement = command == "suggest_placement"
        if not pinned and not (placement and (self.use_ipc or KICAD_BACKEND == "ipc")):
            return None
        alive = self._ipc_session_alive()
        # Placement proposals belong to the live snapshot. Even a confirmed
        # editor close must not redirect an apply to the saved file.
        if not alive and not placement and self._kicad_closed_pinned_board():
            self._downgrade_session_to_swig()
            return None
        path = getattr(self, "session_board_path", None)
        if not alive or not self.use_ipc or not self.ipc_board_api:
            if placement:
                message = "IPC unavailable for suggest_placement: KiCad is not answering."
                details = (
                    "No file fallback attempted. Wait for KiCad and try again, or use "
                    "open_project to select the board and preview the placement again."
                )
            else:
                message = f"{command}: KiCad is not answering over IPC; nothing was done"
                details = (
                    f"{path} is open in KiCad, so the file was not used instead: KiCad may hold "
                    "unsaved changes, and its next save would overwrite an edit to the file. "
                    "KiCad may be busy or showing a dialog; try again when it responds. If the "
                    "board is no longer open in KiCad, call open_project to work on the file."
                )
        elif (
            pinned
            and path
            and command not in self._IPC_BOARD_READS
            and not self._ipc_board_path_matches(path)
        ):
            message = f"{command}: KiCad did not confirm over IPC that it has the board open; nothing was done"
            details = (
                f"This session edits {path}. KiCad has another board open, has closed this "
                "one, or did not answer. Open the board in KiCad and try again, or call "
                "open_project to choose the board to work on."
            )
        else:
            return None
        return {
            "success": False,
            "message": message,
            "errorDetails": details,
            "_backend": "ipc",
            "_realtime": False,
        }

    def _refresh_ipc_board_api(self) -> bool:
        """Refresh the IPC board API after KiCAD or a board becomes available."""
        ipc_backend = getattr(self, "ipc_backend", None)
        if not ipc_backend or not ipc_backend.is_connected():
            self.ipc_board_api = None
            return False

        try:
            self.ipc_board_api = ipc_backend.get_board()
            return True
        except Exception as e:
            logger.warning(f"Connected to KiCAD IPC, but no board API is available yet: {e}")
            self.ipc_board_api = None
            return False

    def _try_enable_ipc_backend(self, force: bool = False) -> bool:
        """Try to switch an already-running interface to IPC when KiCAD is available."""
        if KICAD_BACKEND == "swig":
            return False

        ipc_backend = getattr(self, "ipc_backend", None)
        if self.use_ipc and ipc_backend and ipc_backend.is_connected():
            self._refresh_ipc_board_api()
            return True

        if not force and not KiCADProcessManager.is_running():
            return False

        try:
            from kicad_api.ipc_backend import IPCBackend

            backend = ipc_backend or IPCBackend()
            if not backend.is_connected():
                backend.connect()

            self.ipc_backend = backend
            self.use_ipc = True
            self._refresh_ipc_board_api()
            logger.info("Switched to IPC backend after KiCAD became available")
            return True
        except Exception as e:
            logger.info(f"Runtime IPC connection not available: {e}")
            return False

    def _backend_status(self) -> Dict[str, Any]:
        """Return backend status fields for command responses.

        When a project is loaded, the session pin is the truth about which
        backend serves board commands — reporting connectivity alone misled
        users in #223 (get_backend_state said "ipc" while every project
        command actually ran on SWIG).
        """
        ipc_backend = getattr(self, "ipc_backend", None)
        ipc_connected = ipc_backend.is_connected() if ipc_backend else False
        session = getattr(self, "session_backend", None)
        backend = session or ("ipc" if self.use_ipc and ipc_connected else "swig")
        return {
            "backend": backend,
            "realtime_sync": backend == "ipc" and ipc_connected,
            "ipc_connected": ipc_connected,
        }

    @staticmethod
    def _normalize_ipc_layer_name(layer: Any) -> str:
        """Convert a KiCad IPC layer enum to a canonical name such as ``B.Cu``."""
        from kicad_api.ipc_backend import ipc_layer_name

        return ipc_layer_name(layer)

    def _result_backend_for_command(self, command: str, result: Dict[str, Any]) -> str:
        """Return the backend label for a command result."""
        if command in {
            "get_backend_info",
            "get_backend_state",
            "check_kicad_ui",
            "launch_kicad_ui",
        }:
            return result.get("backend", "ipc" if self.use_ipc else "swig")

        if command in self.IPC_DIRECT_COMMANDS:
            return "ipc" if self.use_ipc else "unavailable"

        # Wrapper commands such as save_board/save_as may deliberately route
        # through handle_command("save_project", ...). Preserve the backend
        # selected by that nested dispatch instead of relabelling an IPC save
        # as SWIG at the outer command boundary.
        return result.get("_backend", "swig")

    def _check_outline_target(self, params, target):
        if self._session_allows_ipc():
            required = (
                self.use_ipc
                or KICAD_BACKEND == "ipc"
                or getattr(self, "session_backend", None) == "ipc"
            )
            self._try_enable_ipc_backend()
            if self.use_ipc and self.ipc_board_api and self._ipc_session_alive():
                bound = self.ipc_board_api._board_file_path()
                if not bound or not Path(bound).is_absolute():
                    return "Cannot verify the bound IPC board path"
                bound = self._normalize_board_path(bound)
                live = self._normalize_board_path(self.ipc_board_api.get_open_board_path())
                if bound != live or (target and target != bound):
                    return "IPC board does not match the loaded board"
                target = bound
            elif required or self.use_ipc:
                return "IPC unavailable. No file fallback attempted."
        for key in self._BOARD_TARGET_PARAMS:
            if params.get(key) and self._normalize_board_path(params[key]) != target:
                return "Requested board does not match the loaded board"
        return None

    def handle_command(self, command: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Route command to appropriate handler, preferring IPC when available"""
        logger.info(f"Handling command: {command}")
        logger.debug(f"Command parameters: {params}")

        try:
            if (
                IPC_ONLY
                and command in TOOL_SCHEMAS
                and command not in self.command_routes
                and command not in self.IPC_CAPABLE_COMMANDS
            ):
                return {
                    "success": False,
                    "message": f"{command} needs the SWIG backend, which is unavailable in IPC-only mode.",
                    "errorDetails": "See #681 for KiCad 11 IPC migration progress.",
                }

            refusal = self._refuse_if_schematic_open(command, params)
            if refusal:
                return refusal

            # Neither net-class tool switches boards. An unrelated path must
            # not bypass the guard on the project the file handler would edit.
            if command in ("create_netclass", "assign_net_to_class"):
                current = self._authoritative_board_path()
                for key in self._BOARD_TARGET_PARAMS:
                    if (
                        current
                        and params.get(key)
                        and self._normalize_board_path(params[key])
                        != self._normalize_board_path(current)
                    ):
                        return {
                            "success": False,
                            "message": "Net class target does not match the loaded board",
                        }

            if command == "set_design_rules" and any(
                key in params for key in self._BOARD_TARGET_PARAMS
            ):
                return self._saved_design_rules(params)

            live_board_access = self._live_board_access(
                command, {} if command == "assign_net_to_class" else params
            )
            if live_board_access == "edit":
                return self._live_board_refusal(command)

            if command == "export_dsn" and getattr(self, "session_backend", None) == "ipc":
                pin = self._authoritative_board_path()
                if pin:
                    if params.get("boardPath") and self._normalize_board_path(
                        params["boardPath"]
                    ) != self._normalize_board_path(pin):
                        return {
                            "success": False,
                            "message": "DSN target does not match the pinned board",
                        }
                    params = {**params, "boardPath": pin}

            # Capture the IPC pin before a downgrade can change the session identity.
            # Keep implicit targets implicit for IPC, but constrain any file retry.
            drc_pin = None
            if (
                command in ("run_drc", "get_drc_violations")
                and getattr(self, "session_backend", None) == "ipc"
            ):
                from utils.drc import drc_target_matches

                drc_pin = self._authoritative_board_path()
                if drc_pin and not drc_target_matches(drc_pin, params):
                    return dict(success=False, message="DRC target does not match the pinned board")

            if command in self.OUTLINE_COMMANDS:
                target = self._normalize_board_path(self._authoritative_board_path())
                refusal = self._check_outline_target(params, target)
                if refusal:
                    return {"success": False, "message": refusal}
                if not self._session_allows_ipc() and self._ipc_board_path_matches(target):
                    if command != "list_graphics":
                        return {
                            "success": False,
                            "message": "Board is open in KiCad. Reopen the project over IPC before editing.",
                        }
                    live_board_access = "read"
            elif command in self.IPC_CAPABLE_COMMANDS and self._session_allows_ipc():
                self._try_enable_ipc_backend()
                # A preview of another board file does not need KiCad.
                other_file = (
                    command == "get_board_2d_view"
                    and params.get("pcbPath")
                    and self._normalize_board_path(params["pcbPath"])
                    != self._normalize_board_path(getattr(self, "session_board_path", None))
                )
                if not other_file:
                    refusal = self._refuse_if_live_board_unavailable(command)
                    if refusal:
                        return refusal

            # Check if we can use IPC for this command (real-time UI sync).
            # A session pinned to SWIG never routes board commands over IPC,
            # even when IPC is connected — the GUI may hold a stale copy of
            # the board and an IPC save would clobber our edits (#223).
            swig_fallback_note: Optional[str] = None
            ipc_can_serve = (
                self.use_ipc
                and self.ipc_board_api
                and command in self.IPC_CAPABLE_COMMANDS
                and self._session_allows_ipc()
            )

            # KiCad 10 has IPC but no `pcb export specctra`. Keep its SWIG path.
            if ipc_can_serve and command == "export_dsn":
                version_probe = getattr(self.ipc_backend, "running_kicad_version", None)
                version = version_probe() if version_probe else None
                if version and version[:2] < (10, 99):
                    ipc_can_serve = False
                    swig_fallback_note = self._LIVE_BOARD_READ_NOTE

            # An explicit unrelated PCB is a CLI file read, not a live preview.
            if ipc_can_serve and command == "get_board_2d_view" and params.get("pcbPath"):
                ipc_can_serve = self._ipc_board_path_matches(params["pcbPath"])

            if (
                command == "place_component"
                and not ipc_can_serve
                and (
                    getattr(self, "session_backend", None) == "ipc"
                    or (self.use_ipc and self._session_allows_ipc())
                )
            ):
                return {"success": False, "message": "Live PCB unavailable; nothing placed"}
            if (
                command in ("create_netclass", "set_design_rules")
                and self._session_allows_ipc()
                and self.use_ipc
                and not ipc_can_serve
            ):
                return {
                    "success": False,
                    "message": "Cannot confirm the live project; no net class written",
                }
            if (
                command == "edit_component"
                and not ipc_can_serve
                and (
                    getattr(self, "session_backend", None) == "ipc"
                    or (self.use_ipc and self._session_allows_ipc())
                )
            ):
                return {"success": False, "message": "Live PCB unavailable; no fields changed"}
            if (
                command == "move_footprint_text"
                and self.use_ipc
                and self._session_allows_ipc()
                and not ipc_can_serve
            ):
                return {"success": False, "message": "Live PCB unavailable; no text changed"}
            if (
                command == "group_components"
                and self.use_ipc
                and self._session_allows_ipc()
                and not ipc_can_serve
            ):
                return {"success": False, "message": "Live PCB unavailable; no group created"}

            if command == "add_copper_keepout" and not ipc_can_serve:
                return {
                    "success": False,
                    "message": "A live KiCad PCB editor with IPC is required for copper keepouts; no file fallback was attempted",
                }

            if ipc_can_serve:
                ipc_handler_name = self.IPC_CAPABLE_COMMANDS[command]
                ipc_handler = getattr(self, ipc_handler_name, None)

                if ipc_handler:
                    logger.info(f"Using IPC backend for {command} (real-time sync)")
                    result = ipc_handler(params)

                    # Reactive fallback: if an IPC read could not answer because no
                    # document is open, retry on the SWIG/file backend rather than
                    # surfacing the misleading IPC failure to the caller.
                    no_open_doc = (
                        isinstance(result, dict)
                        and not result.get("success")
                        and result.get("_no_open_document")
                    )
                    if command in self.FILE_ANSWERABLE_READS and no_open_doc:
                        swig_fallback_note = (
                            "the live KiCad reported no open document; answered from "
                            "the file (SWIG) backend instead of IPC"
                        )
                    else:
                        # Add indicator that IPC was used. An IPC handler that
                        # delegated to the SWIG code tags its reply
                        # ``_backend: "swig"``; that work touched the server's
                        # board copy, not the live KiCad board, so it must not
                        # be reported as realtime (#553).
                        if isinstance(result, dict):
                            if result.get("_backend") == "swig":
                                result["_realtime"] = False
                                result.setdefault(
                                    "_backend_note",
                                    "this request was handled by the SWIG code on the "
                                    "server's copy of the board, not over IPC, so the "
                                    "board open in the KiCad editor does not reflect it",
                                )
                            else:
                                result["_backend"] = "ipc"
                                result["_realtime"] = True
                                self._warn_footprint_update_loss(command, params, result)

                        logger.debug(f"IPC command result: {result}")
                        return result

            if command == "suggest_placement":
                for key in self._BOARD_TARGET_PARAMS:
                    if (
                        params.get(key)
                        and self._normalize_board_path(params[key])
                        != self._authoritative_board_path()
                    ):
                        return {
                            "success": False,
                            "message": "Requested board does not match the loaded board",
                        }

            # Fall back to SWIG-based handler
            if drc_pin:
                params = {**params, "boardPath": drc_pin}
            if self.use_ipc and command in self.IPC_CAPABLE_COMMANDS and self._session_allows_ipc():
                logger.warning(
                    f"IPC handler not available for {command}, falling back to SWIG (deprecated)"
                )

            # A CLI-only worker cannot load a SWIG board. An explicit saved-file
            # export in that case must not change the session or need pcbnew.
            if (
                command == "export_dsn"
                and params.get("boardPath")
                and self.board is None
                and sys.modules.get("pcbnew") is None
            ):
                from commands.specctra import export_specctra

                result = export_specctra(Path(params["boardPath"]).absolute(), params)
                result.update(_backend="cli", _realtime=False)
                return result

            # A boardPath that is not the loaded board is loaded first, for the
            # whole interface, so every handler works on the board the caller named.
            self._board_switch_note = None
            refusal = self._load_board_named_by_params(command, params)
            if refusal:
                return refusal

            # Get the handler for the command
            handler = self.command_routes.get(command)

            if handler:
                # Execute the command
                result = handler(params)
                logger.debug(f"Command result: {result}")
                # Tell the caller the session moved to boardPath: its next command
                # without boardPath acts on that board.
                note = getattr(self, "_board_switch_note", None)
                if note and isinstance(result, dict):
                    result.setdefault("sessionBoardPath", note["boardPath"])
                    result["boardSwitchWarning"] = note["warning"]

                # Add backend indicator
                if isinstance(result, dict):
                    backend = self._result_backend_for_command(command, result)
                    result["_backend"] = backend
                    result["_realtime"] = bool(
                        backend == "ipc" and result.get("realtime", self.use_ipc)
                    )
                    # Explain why an IPC-capable command ran on SWIG while IPC
                    # was connected: the session is pinned (#223).
                    if (
                        command in self.IPC_CAPABLE_COMMANDS
                        and getattr(self, "session_backend", None) == "swig"
                        and self.use_ipc
                        and self._ipc_session_alive()
                    ):
                        result["_backend_note"] = (
                            "session pinned to swig: the project was loaded via SWIG "
                            "and the live KiCad GUI does not hold this board, so IPC "
                            "is not used to avoid divergent board state (issue #223). "
                            "Reopen the project while it is open in the GUI to pin IPC."
                        )
                    # A no-open-document fallback is the more specific explanation when
                    # an IPC read was redirected to SWIG for this command.
                    if swig_fallback_note:
                        result["_backend_note"] = swig_fallback_note
                    if live_board_access == "read" and result.get("success"):
                        result["_backend_note"] = self._LIVE_BOARD_READ_NOTE
                    # File fallback runs kicad-cli on the board file. In a realtime
                    # session the live board can differ from that file, and a
                    # clean report said nothing about it (#553).
                    if (
                        command in ("run_drc", "get_drc_violations")
                        and result.get("success")
                        and getattr(self, "session_backend", None) == "ipc"
                        and self._ipc_session_alive()
                    ):
                        result["checkedSource"] = "file"
                        result.setdefault("warnings", []).append(
                            "DRC checked the board file on disk, not the board open in "
                            "KiCad. Changes made in the KiCad editor or by realtime (IPC) "
                            "tools since the last save are not included; run "
                            "save_project first to check them."
                        )

                # Update board reference if command was successful
                if result.get("success", False):
                    if command == "create_project" or command == "open_project":
                        logger.info("Updating board reference...")
                        # Get board from the project commands handler
                        self.board = self.project_commands.board

                        # Detect SWIG dehydration before claiming success.
                        # Without this, every later board op sees a raw
                        # SwigPyObject and raises AttributeError, while the
                        # MCP keeps reporting "Opened project" — the exact
                        # symptom users hit on KiCAD nightlies.
                        if not self._is_board_healthy():
                            board_path = (result.get("project") or {}).get("boardPath")
                            recovered = None
                            if board_path:
                                logger.warning(
                                    "Board after %s is SWIG-dehydrated; attempting recovery",
                                    command,
                                )
                                recovered = self._safe_load_board(board_path)
                            if recovered is not None:
                                self.board = recovered
                                self.project_commands.board = recovered
                                result.setdefault("warnings", []).append(
                                    "SWIG board proxy was dehydrated on load; "
                                    "recovered via pcbnew module reload"
                                )
                            else:
                                # The load failed for good — drop any pin left
                                # over from a previously loaded project so a
                                # stale "ipc" pin can't route later commands
                                # to the old board's IPC context (#223).
                                self.session_backend = None
                                self.session_board_path = None
                                # Surface the truth — never claim success when
                                # the board is unusable.
                                return {
                                    "success": False,
                                    "message": (
                                        f"{command} loaded the board but the SWIG "
                                        "proxy is dehydrated and recovery failed"
                                    ),
                                    "errorDetails": (
                                        "pcbnew.LoadBoard returned a BOARD whose "
                                        "method dispatch is missing (raw SwigPyObject). "
                                        "This indicates SWIG state corruption in the "
                                        "current Python process — restart the MCP "
                                        "server to recover."
                                    ),
                                    "_backend": "swig",
                                    "_realtime": False,
                                }
                        self._update_command_handlers()
                        # Record the file's signature so subsequent auto-saves
                        # can detect external modifications and refuse to
                        # overwrite them.
                        self._record_board_signature()
                        self._last_auto_save_status = None
                        # Pin the session to one backend for this project's
                        # lifetime (#223). Reports the pin on the result so
                        # callers can see which backend owns the session.
                        self._pin_session_backend(self._current_board_path())
                        result["_backend"] = self.session_backend
                        result["_realtime"] = self.session_backend == "ipc"
                        result["sessionBackend"] = self.session_backend
                    elif command == "save_project":
                        self._record_board_signature()
                        self._last_auto_save_status = None
                    elif command in self._BOARD_MUTATING_COMMANDS:
                        # A preview changed nothing, so there is nothing to
                        # save. Saving here anyway wrote whatever unsaved edits
                        # the loaded board held (and made a backup) while the
                        # reply said "nothing saved".
                        if isinstance(result, dict) and result.get("dryRun") is True:
                            return result
                        # Auto-save after every board mutation via SWIG.
                        # Prevents data loss if Claude hits context limit before
                        # an explicit save_project call.  When auto-save refuses
                        # because the on-disk file changed externally, surface
                        # a warning to the caller so they don't believe their
                        # mutation was persisted.
                        # set_stackup_layer already wrote the (stackup) section,
                        # which pcbnew cannot edit. Reload that file first so
                        # this save sees our write instead of refusing it as an
                        # external change, and so the in-memory board matches.
                        if (
                            command == "set_stackup_layer"
                            and isinstance(result, dict)
                            and result.get("success")
                            and not self._reload_stackup_file()
                        ):
                            result.setdefault("warnings", []).append(
                                "Stackup was written to the board file, but the "
                                "in-memory board could not be reloaded. Auto-save "
                                "was skipped so it would not overwrite that file."
                            )
                            return result
                        save_status = self._auto_save_board()
                        self._last_auto_save_status = save_status
                        if isinstance(result, dict) and not save_status.get("saved"):
                            if save_status.get("warning"):
                                result.setdefault("warnings", []).append(save_status["warning"])
                            result["autoSave"] = save_status

                return result
            else:
                logger.error(f"Unknown command: {command}")
                return {
                    "success": False,
                    "message": f"Unknown command: {command}",
                    "errorDetails": "The specified command is not supported",
                }

        except SchematicLoadError as e:
            # Backstop: any load site missed by the per-handler conversion
            # still yields the structured, diagnosed error rather than the
            # generic "Error handling command" below.
            logger.error(f"Schematic load failed handling {command}: {e}")
            return e.to_response()
        except Exception as e:
            # Get the full traceback
            traceback_str = traceback.format_exc()
            logger.error(f"Error handling command {command}: {str(e)}\n{traceback_str}")
            return {
                "success": False,
                "message": f"Error handling command: {command}",
                "errorDetails": f"{str(e)}\n{traceback_str}",
            }

    # Board-mutating commands that trigger auto-save on SWIG path
    _BOARD_MUTATING_COMMANDS = {
        # add_layer mutates the copper stackup in memory; without auto-save it
        # reported success and wrote nothing to disk (#222).
        "add_layer",
        # Writes the (stackup) section of the .kicad_pcb. pcbnew has no
        # setter for it, so the command edits the file and the handler above
        # reloads before this auto-save runs.
        "set_stackup_layer",
        # modify_trace mutates track.SetWidth()/SetLayer()/SetNet() on the
        # in-memory SWIG board but has no save of its own; without this entry
        # it reported success and wrote nothing to disk, identical to #222.
        "modify_trace",
        "place_component",
        "align_components",
        "move_component",
        "rotate_component",
        "delete_component",
        "group_components",
        "edit_component",
        "route_trace",
        "route_differential_pair",
        "route_arc_trace",
        "route_pad_to_pad",
        "add_via",
        "delete_trace",
        "add_net",
        "add_board_outline",
        "clear_board_outline",
        "replace_board_outline",
        "delete_graphic",
        "update_graphic",
        "add_mounting_hole",
        "add_text",
        "add_board_text",
        "move_footprint_text",
        "add_copper_pour",
        "refill_zones",
        "import_svg_logo",
        "sync_schematic_to_board",
        "create_board_from_schematic",
        "connect_passthrough",
        "connect_to_net",
        "set_footprint_type",
    }

    # Board edits with no IPC route: they change the server's SWIG copy of the
    # board, or the board file underneath KiCad. Refused while IPC owns the live
    # board (#606).
    _BOARD_EDITS_WITHOUT_IPC = {
        "add_gnd_stitching_vias",
        "add_layer",
        "assign_net_to_class",
        "autoroute",
        "hierarchical_place",
        "import_ses",
        "import_svg_logo",
        "set_net_color",
        "set_stackup_layer",
        "sync_schematic_to_board",
    }

    # Whether a call edits, read with each handler's own defaults. A call that
    # does not is a preview and is answered as a read.
    _BOARD_WRITE_CONDITIONS = {
        "add_gnd_stitching_vias": lambda p: not bool(p.get("dryRun", False)),
        "sync_schematic_to_board": lambda p: not bool(p.get("dryRun")),
    }

    # Board reads with no IPC route: they answer from the server's SWIG copy or
    # the board file. While IPC owns the live board the reply says so (#606).
    _BOARD_READS_WITHOUT_IPC = {
        "audit_via_nets",
        "export_3d_cli",
        "export_drill",
        "export_gencad",
        "export_gerber_single",
        "export_gerbers",
        "export_ipc2581",
        "export_ipcd356",
        "export_odb",
        "export_pcb_dxf",
        "export_pcb_pdf",
        "export_pcb_svg",
        "export_pos",
    }

    # Parameters naming the board file a command works on, in lookup order.
    _BOARD_TARGET_PARAMS = ("boardPath", "pcbPath")

    _LIVE_BOARD_READ_NOTE = (
        "answered from the board file (or the server's copy of it), not the board open "
        "in the KiCad editor: changes made in KiCad or over IPC since the last save are "
        "not included. Run save_board first to include them."
    )

    def _live_board_access(self, command: str, params: Dict[str, Any]) -> Optional[str]:
        """Return "edit" or "read" when a command with no IPC route reaches the board IPC owns."""
        if command in self._BOARD_EDITS_WITHOUT_IPC:
            condition = self._BOARD_WRITE_CONDITIONS.get(command)
            access = "edit" if condition is None or condition(params) else "read"
        elif command in self._BOARD_READS_WITHOUT_IPC:
            access = "read"
        else:
            return None
        self._connect_ipc_if_kicad_started()
        target = next((params[k] for k in self._BOARD_TARGET_PARAMS if params.get(k)), None)
        if not self._ipc_owns_live_board(target):
            return None
        if not self._ipc_session_alive() and self._kicad_closed_pinned_board():
            self._downgrade_session_to_swig()
            return None
        return access

    def _live_board_refusal(self, command: str) -> Dict[str, Any]:
        """Reply for a board edit that has no IPC route while IPC owns the live board."""
        return {
            "success": False,
            "message": (
                f"Refusing {command}: the board is open in KiCad and edited over IPC, "
                f"and {command} has no IPC route"
            ),
            "errorDetails": (
                "It would change only the server's copy of the board, or the board file "
                "underneath KiCad: the editor would not show it, and KiCad's next save "
                "would overwrite it. To edit the file instead, save the board (save_board), "
                "close it in KiCad, then call open_project."
            ),
            "boardOpenInKicad": True,
        }

    # Commands that write a .kicad_sch file. They are refused while the target
    # project's schematic is open in KiCad (_refuse_if_schematic_open). Those in
    # _SCHEMATIC_WRITE_CONDITIONS write only when their parameters ask for it.
    _SCHEMATIC_MUTATING_COMMANDS = {
        "add_hierarchical_sheet",
        "add_library_symbol_property",
        "add_no_connect",
        "add_schematic_component",
        "add_schematic_hierarchical_label",
        "add_schematic_net_label",
        "add_schematic_text",
        "add_schematic_wire",
        "add_sheet_pin",
        "annotate_schematic",
        "autoplace_schematic_fields",
        "backannotate_footprints",
        "batch_add_and_connect",
        "batch_add_components",
        "batch_add_no_connects",
        "batch_connect",
        "batch_edit_schematic_components",
        "batch_set_schematic_property_positions",
        "connect_passthrough",
        "connect_to_net",
        "create_hierarchical_subsheet",
        "create_project",
        "create_schematic",
        "delete_schematic_component",
        "delete_schematic_net_label",
        "delete_schematic_wire",
        "edit_schematic_component",
        "enrich_datasheets",
        "import_eagle_project",
        "lint_offgrid",
        "lint_schematic_cosmetic",
        "move_schematic_component",
        "move_schematic_net_label",
        "remove_hierarchical_sheet",
        "remove_schematic_component_property",
        "repair_flat_symbols",
        "replace_instance_lib_ids",
        "replace_schematic_component",
        "rotate_schematic_component",
        "set_component_variant",
        "set_schematic_component_property",
        "set_schematic_property_position",
        "set_schematic_rectangle",
        "set_schematic_paper",
        "set_sheet_property",
        "snap_to_grid",
        "suggest_schematic_declutter",
        "update_symbol_from_library",
    }

    # Whether a call writes, read the same way and with the same defaults as
    # each handler reads its parameters.
    _SCHEMATIC_WRITE_CONDITIONS = {
        "backannotate_footprints": lambda p: not bool(p.get("dryRun", False)),
        "enrich_datasheets": lambda p: not bool(p.get("dry_run", False)),
        "lint_offgrid": lambda p: bool(p.get("fix", False)),
        "lint_schematic_cosmetic": lambda p: not bool(p.get("dryRun", False)),
        "repair_flat_symbols": lambda p: not bool(p.get("dryRun", True))
        and str(p.get("path", "")).endswith(".kicad_sch"),
        "suggest_schematic_declutter": lambda p: bool(p.get("apply", False)),
    }

    # Parameters naming the schematic a command edits, in lookup order.
    _SCHEMATIC_PATH_PARAMS = ("schematicPath", "parentSchematicPath", "schematic_path")

    @classmethod
    def _schematic_write_targets(cls, command: str, params: Dict[str, Any]) -> List[str]:
        """The .kicad_sch files a command call would write, [] if none."""
        condition = cls._SCHEMATIC_WRITE_CONDITIONS.get(command)
        if condition and not condition(params):
            return []
        if command == "repair_flat_symbols":
            return [str(params["path"])]
        if command == "create_schematic":
            # Same output path as create_schematic: `path` is a .kicad_sch file
            # or a directory. Only an existing file can be open and overwritten.
            path, name = params.get("path"), str(params.get("name", ""))
            if path and str(path).endswith(".kicad_sch"):
                target = str(path)
            else:
                base = name if name.endswith(".kicad_sch") else f"{name}.kicad_sch"
                target = os.path.join(str(path), base) if path else base
            return [target] if os.path.exists(target) else []
        if command == "create_project":
            # Same project path as create_project, which copies a blank
            # schematic over <name>.kicad_sch.
            name = str(params.get("name") or params.get("projectName", "New_Project"))
            project = os.path.join(str(params.get("path", os.getcwd())), name)
            if not project.endswith(".kicad_pro"):
                project += ".kicad_pro"
            target = project.replace(".kicad_pro", ".kicad_sch")
            return [target] if os.path.exists(target) else []
        if command == "import_eagle_project":
            # Same output path as import_eagle_project, which writes
            # <output_dir>/<name>.kicad_sch only when it finds an Eagle .sch.
            board = params.get("board_file")
            if not board:
                return []
            eagle_sch = (
                params.get("schematic_file")
                or params.get("sch_file")
                or os.path.splitext(board)[0] + ".sch"
            )
            if not os.path.exists(eagle_sch):
                return []
            name = re.sub(r'[<>:"/\\|?* ]', "_", params.get("project_name") or Path(board).stem)
            output_dir = params.get("output_dir") or os.path.join(
                os.path.dirname(os.path.abspath(board)), name
            )
            target = os.path.join(output_dir, name + ".kicad_sch")
            return [target] if os.path.exists(target) else []
        if command == "backannotate_footprints" and not params.get("schematicPath"):
            # Without schematicPath it walks the sheet tree of the board's
            # same-named root schematic.
            if params.get("boardPath"):
                return [str(Path(params["boardPath"]).with_suffix(".kicad_sch"))]
            return []
        if command == "update_symbol_from_library":
            # Same selection as update_symbol_from_library.
            if params.get("schematicPath"):
                return [str(params["schematicPath"])]
            if params.get("schematicPaths"):
                return [str(p) for p in params["schematicPaths"]]
            if params.get("projectsDir"):
                return [
                    str(p)
                    for p in Path(params["projectsDir"]).glob("*/*.kicad_sch")
                    if ".history" not in p.parts and "backup" not in p.parts
                ]
            return []
        for key in cls._SCHEMATIC_PATH_PARAMS:
            if params.get(key):
                return [str(params[key])]
        return []

    @staticmethod
    def _project_root_schematics(schematic_path: str) -> List[Path]:
        """Root schematic(s) of the project that owns a sheet.

        The project is the nearest .kicad_pro in the sheet's directory or above
        it; without one, the sheet is its own root.
        """
        path = Path(os.path.abspath(schematic_path))
        for directory in [path.parent, *path.parent.parents]:
            projects = sorted(directory.glob("*.kicad_pro"))
            if projects:
                return [p.with_suffix(".kicad_sch") for p in projects]
        return [path]

    def _open_schematics(self) -> List[Dict[str, str]]:
        """Root schematics open in the live KiCad GUI, or [] when unknown."""
        backend = getattr(self, "ipc_backend", None)
        if not (backend and backend.is_connected()):
            if not KiCADProcessManager.is_running():
                return []
            # A separate connection, so a SWIG session stays as it is.
            backend = getattr(self, "_schematic_probe_backend", None)
            if backend is None or not backend.is_connected():
                try:
                    from kicad_api.ipc_backend import IPCBackend

                    backend = IPCBackend()
                    backend.connect()
                except Exception as e:
                    logger.debug(f"Cannot ask KiCad for open schematics: {e}")
                    return []
                self._schematic_probe_backend = backend
        return backend.get_open_schematics()

    @staticmethod
    def _schematic_is_open(roots: List[Path], open_schematics: List[Dict[str, str]]) -> bool:
        """Whether KiCad has one of these root schematics open.

        A full path is compared when KiCad reports the project; otherwise only
        the file name can be, which also matches a same-named project elsewhere.
        """
        root_paths = {os.path.normcase(str(r)) for r in roots}
        root_names = {r.name for r in roots}
        for doc in open_schematics:
            if doc["path"]:
                if os.path.normcase(os.path.abspath(doc["path"])) in root_paths:
                    return True
            elif doc["name"] in root_names:
                return True
        return False

    def _refuse_if_schematic_open(
        self, command: str, params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Refuse a schematic edit while KiCad has that schematic open.

        KiCad keeps its own copy of an open schematic and does not reload it
        when the file changes on disk, so the GUI would show the old schematic
        and saving there would overwrite the edit. KiCad 10's IPC API cannot
        reload a schematic, but it does report which one is open.
        """
        if command not in self._SCHEMATIC_MUTATING_COMMANDS or ALLOW_OPEN_SCHEMATIC_EDITS:
            return None
        if interactive_schematic.INTERACTIVE_SCHEMATIC:
            # The opt-in Windows reload asks KiCad to reload after each edit.
            return None
        targets = self._schematic_write_targets(command, params)
        if not targets:
            return None
        open_schematics = self._open_schematics()
        if not open_schematics:
            return None
        target = next(
            (
                t
                for t in targets
                if self._schematic_is_open(self._project_root_schematics(t), open_schematics)
            ),
            None,
        )
        if target is None:
            return None
        return {
            "success": False,
            "message": (
                f"Refusing {command}: the schematic is open in KiCad, which would "
                "overwrite this edit when saved there"
            ),
            "errorDetails": (
                "KiCad keeps its own copy of an open schematic and does not reload "
                "changes made on disk. Save and close the schematic in KiCad, then "
                "retry. Set KICAD_ALLOW_OPEN_SCHEMATIC_EDITS=true to allow edits "
                "anyway."
            ),
            "schematicPath": target,
            "schematicOpenInKicad": True,
        }

    @staticmethod
    def _disk_signature(path: str) -> Optional[Tuple[int, str]]:
        """Return (mtime_ns, sha256_hex) for the file, or None if missing/unreadable.

        The sha256 is always recomputed from disk: the conflict guard in
        ``_auto_save_board`` compares hashes (content), not mtime, so we
        cannot use mtime as a cache key without re-introducing the bug
        where two writes inside one mtime tick on a coarse-resolution
        filesystem (FAT32, network mounts, etc.) would mask a real
        content change.
        """
        try:
            st = Path(path).stat()
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            return (st.st_mtime_ns, h.hexdigest())
        except OSError:
            return None

    def _record_board_signature(self) -> None:
        """Record the current on-disk signature of self.board's file.

        Call this after a fresh load (open_project / create_project) or after
        any save we perform ourselves, so that _auto_save_board() can detect
        when an external actor has modified the file in between.
        """
        if not self.board:
            self._board_disk_signature = None
            return
        try:
            path = self.board.GetFileName()
        except Exception:
            path = None
        self._board_disk_signature = self._disk_signature(path) if path else None

    def _note_own_board_save(self, path: str) -> None:
        """A command saved self.board to ``path`` itself (autoroute, import_ses).

        When that is the board's own file, record its new signature, as
        handle_command does after save_project. Otherwise the next auto-save
        sees the file differ from the signature taken before the command and
        refuses, reporting our own write as an external change. A save to some
        other file leaves the board's file, and its signature, as they were.
        """
        current = self._current_board_path()
        if not current or not path:
            return
        if os.path.normcase(str(Path(path).resolve())) == os.path.normcase(current):
            self._record_board_signature()

    def _current_board_path(self) -> Optional[str]:
        """Return the current board file path, if a healthy board is loaded."""
        board = getattr(self, "board", None)
        if not board or not self._is_board_healthy(board):
            return None
        try:
            path = board.GetFileName()
        except Exception:
            return None
        return str(Path(path).resolve()) if path else None

    def _authoritative_board_path(self) -> Optional[str]:
        """Return the board identity owned by the current backend session.

        For an IPC-owned session, ``session_board_path`` is the lifecycle
        identity and wins over any stale fallback object.  A SWIG-owned
        session is loaded only when it has a healthy in-memory board.  IPC
        connection health is reported separately and must not erase the last
        known identity of an IPC session.
        """
        session_path = getattr(self, "session_board_path", None)
        if getattr(self, "session_backend", None) == "ipc" and session_path:
            return session_path
        return self._current_board_path()

    def _clear_swig_board_state(self) -> None:
        """Remove every reference to a SWIG board that is absent or stale."""
        self.board = None
        self._update_command_handlers()
        self._board_disk_signature = None
        self._last_auto_save_status = None

    def _current_project_file_path(self, board_path: Optional[str]) -> Optional[str]:
        """Best-effort project file path for the currently loaded board."""
        candidates = []
        project_path = getattr(self, "_current_project_path", None)

        if project_path:
            project_path = Path(project_path)
            if project_path.suffix == ".kicad_pro":
                candidates.append(project_path)
            elif board_path:
                candidates.append(project_path / (Path(board_path).stem + ".kicad_pro"))
            elif project_path.is_dir():
                candidates.extend(project_path.glob("*.kicad_pro"))

        if board_path and board_path.endswith(".kicad_pcb"):
            candidates.append(Path(board_path).with_suffix(".kicad_pro"))

        for candidate in candidates:
            if candidate.exists():
                return str(candidate.resolve())

        return str(Path(candidates[0]).resolve()) if candidates else None

    def _dirty_state(self, board_path: Optional[str]) -> Dict[str, Any]:
        """Return the best-known dirty state for the loaded board.

        dirty is intentionally tri-state: True/False when the MCP has evidence,
        None when no reliable disk signature exists.
        """
        if self._ipc_owns_live_board(board_path):
            return {
                "dirty": None,
                "dirtyReason": "Dirty state is unavailable for the live IPC-owned board",
                "diskChangedExternally": False,
            }

        if not board_path:
            return {
                "dirty": False,
                "dirtyReason": "No board is loaded",
                "diskChangedExternally": False,
            }

        last_auto_save = getattr(self, "_last_auto_save_status", None) or {}
        if last_auto_save.get("memChangesUnsaved"):
            return {
                "dirty": True,
                "dirtyReason": "Auto-save refused after a board mutation; memory changes are not saved",
                "diskChangedExternally": bool(last_auto_save.get("diskChangedExternally")),
            }

        expected = getattr(self, "_board_disk_signature", None)
        current = self._disk_signature(board_path)

        if expected is None:
            return {
                "dirty": None,
                "dirtyReason": "No recorded disk signature for the loaded board",
                "diskChangedExternally": False,
            }

        if current is None:
            return {
                "dirty": None,
                "dirtyReason": "Board file is missing or unreadable on disk",
                "diskChangedExternally": False,
            }

        if expected[1] != current[1]:
            return {
                "dirty": True,
                "dirtyReason": "Board file contents changed on disk since this MCP session loaded it",
                "diskChangedExternally": True,
            }

        return {
            "dirty": False,
            "dirtyReason": "Board file matches the MCP recorded disk signature",
            "diskChangedExternally": False,
        }

    def _prune_auto_save_backups(self, backup_dir: str, base_name: str) -> None:
        """Keep only the most recent `_auto_save_backup_keep` backups for `base_name`."""
        try:
            entries = [p for p in Path(backup_dir).iterdir() if p.name.startswith(base_name + ".")]
            entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            for old in entries[self._auto_save_backup_keep :]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError as e:
            logger.debug(f"Backup pruning skipped: {e}")

    def _auto_save_board(self) -> Dict[str, Any]:
        """Save the in-memory board to disk after a SWIG-path mutation.

        Behaviour:
          * If the file's on-disk signature has diverged from the one we
            recorded at load (or at our last successful save), refuse to
            overwrite — an external actor (KiCad GUI, another process, git)
            has touched the file and saving would clobber their changes.
          * Otherwise, copy the existing file to ``<dir>/.mcp-backups/<name>.<ts>``
            (rotating, keeps the most recent `_auto_save_backup_keep`),
            then call pcbnew.SaveBoard().
          * Update the recorded signature on success.
          * If SaveBoard leaves the in-memory BOARD dehydrated (observed on
            KiCAD nightlies after delete_trace + auto-save), reload from disk
            so the next command sees a usable proxy instead of a SwigPyObject.

        Returns a status dict that handle_command merges into the caller's
        response so warnings about refused saves are visible:
          {"saved": True,  "boardPath": ..., "backup": <path-or-None>}
          {"saved": False, "skipped": <reason>}                      -- nothing to save
          {"saved": False, "warning": ..., "diskChangedExternally": True, ...}
          {"saved": False, "error": ...}                             -- pcbnew error
        """
        if not self.board:
            return {"saved": False, "skipped": "no board loaded"}

        try:
            board_path = self.board.GetFileName()
        except Exception as e:
            return {"saved": False, "skipped": f"GetFileName failed: {e}"}

        if not board_path:
            return {"saved": False, "skipped": "no board path"}

        expected = self._board_disk_signature
        current = self._disk_signature(board_path)

        # Only refuse if the file's CONTENT (sha256) has actually diverged
        # from what we recorded. mtime alone is not a conflict signal —
        # `touch`, atime-driven backups, or even some MCP read paths can
        # advance mtime without changing content, and refusing on that
        # basis traps users in a state where every write needs an explicit
        # save_project workaround.
        #
        # If expected is None, treat this as "first save" and proceed —
        # otherwise pre-existing setups (open_project ran before this guard
        # was introduced) would never be able to save.
        if expected is not None and current is not None and expected[1] != current[1]:
            warning = (
                "Auto-save refused: the on-disk PCB file's contents changed "
                "externally since this MCP session loaded it. To avoid "
                "clobbering those changes, the in-memory mutation has NOT "
                "been written to disk. Reload via open_project to refresh, "
                "then re-apply the change."
            )
            logger.warning(f"{warning} ({board_path})")
            logger.warning(f"  expected sha256={expected[1][:12]}… mtime_ns={expected[0]}")
            logger.warning(f"  current  sha256={current[1][:12]}… mtime_ns={current[0]}")
            return {
                "saved": False,
                "warning": warning,
                "boardPath": board_path,
                "diskChangedExternally": True,
                "expectedMtimeNs": expected[0],
                "currentMtimeNs": current[0],
                "memChangesUnsaved": True,
            }

        # Content matches but mtime advanced (e.g. external `touch`): refresh
        # the recorded mtime so we don't re-hash on every subsequent call.
        if expected is not None and current is not None and expected != current:
            self._board_disk_signature = current

        # Make a rotating backup of the existing file (best-effort).
        backup_path: Optional[str] = None
        if current is not None:
            try:
                board_p = Path(board_path)
                backup_dir_p = (
                    board_p.parent if board_p.parent != Path("") else Path(".")
                ) / ".mcp-backups"
                backup_dir_p.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
                base = board_p.name
                backup_dir = str(backup_dir_p)
                backup_path = str(backup_dir_p / f"{base}.{stamp}")
                shutil.copy2(board_path, backup_path)
                self._prune_auto_save_backups(backup_dir, base)
            except OSError as e:
                logger.warning(f"Auto-save backup failed (continuing): {e}")
                backup_path = None

        # Write the board.
        try:
            with preserve_project_settings(board_path):
                pcbnew.SaveBoard(board_path, self.board)
            logger.debug(f"Auto-saved board to: {board_path}")
            self._board_disk_signature = self._disk_signature(board_path)
        except Exception as e:
            logger.warning(f"Auto-save failed: {e}")
            return {"saved": False, "error": str(e), "backup": backup_path}

        # Post-save dehydration check. If the BOARD lost its bindings during
        # save, reload from disk while we still know the path. board_path is
        # guaranteed non-empty here (we returned early above otherwise).
        if not self._is_board_healthy():
            logger.warning(
                "Board became dehydrated during auto-save; reloading from %s",
                board_path,
            )
            recovered = self._safe_load_board(board_path)
            if recovered is not None:
                self.board = recovered
                self._update_command_handlers()
            else:
                logger.error(
                    "Board dehydration after auto-save is unrecoverable — "
                    "subsequent commands will fail until MCP restart"
                )

        return {"saved": True, "boardPath": board_path, "backup": backup_path}

    def _update_command_handlers(self) -> None:
        """Update board reference in all command handlers"""
        logger.debug("Updating board reference in command handlers")
        self.project_commands.board = self.board
        self.board_commands.board = self.board
        self.component_commands.board = self.board
        self.net_copper_commands.board = self.board
        self.routing_commands.board = self.board
        self.stackup_commands.board = self.board
        self.via_summary_commands.board = self.board
        self.design_rule_commands.board = self.board
        self.export_commands.board = self.board
        self.freerouting_commands.board = self.board

    # Stable BOARD methods used to detect SWIG dehydration. Newer KiCAD nightly
    # builds occasionally return a raw SwigPyObject from pcbnew.LoadBoard after
    # certain mutating sequences (delete_trace, refill_zones, …) — the proxy
    # type-checks but every method access raises AttributeError. Probing for
    # these methods catches that state without segfaulting.
    _BOARD_HEALTH_METHODS = (
        "GetDesignSettings",
        "GetBoardEdgesBoundingBox",
        "GetFileName",
    )

    # Probing the BOARD alone is not enough. SWIG dehydration can leave the
    # BOARD dispatching fine while every child item it hands back is a raw
    # SwigPyObject — that is exactly the #247 shape, and it is why this check
    # silently passed while users' next command died on a dead footprint
    # proxy. Sample one child item as well.
    _ITEM_HEALTH_METHODS = ("GetPosition",)

    def _is_board_healthy(self, board: Optional[Any] = None) -> bool:
        """Return True if the board (default self.board) has live SWIG dispatch.

        Checks the BOARD *and* a sampled child item: the two can rot
        independently, and a healthy BOARD with dead children is the more
        common failure (#247).
        """
        target = board if board is not None else self.board
        if target is None:
            return False
        if not all(hasattr(target, m) for m in self._BOARD_HEALTH_METHODS):
            return False

        # Child probe is best-effort: a board with no footprints is healthy,
        # and a backend whose GetFootprints is absent (IPC doubles, mocks)
        # must not be reported as broken on that basis alone.
        get_footprints = getattr(target, "GetFootprints", None)
        if not callable(get_footprints):
            return True
        try:
            footprints = get_footprints()
            first = next(iter(footprints), None)
        except Exception:
            # Iteration itself blowing up is the damage we are looking for.
            return False
        if first is None:
            return True
        return all(hasattr(first, m) for m in self._ITEM_HEALTH_METHODS)

    # Commands whose ``boardPath`` names the board to work on. Before, such a path
    # was accepted and then ignored: with nothing loaded, autoroute refused with
    # "No board is loaded" even though boardPath was given, and with a different
    # board loaded it routed that board and saved it over boardPath.
    _BOARD_PATH_COMMANDS = {"autoroute", "export_dsn", "import_ses", "place_component"}

    def _load_board_named_by_params(
        self, command: str, params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Load ``params["boardPath"]`` when it is not the board this session holds.

        The switch goes through ``_handle_open_board`` (board reference, every command
        handler, disk signature, project path and symbol libraries, session pin), so
        the whole interface moves to that board, as open_project would move it. Paths
        are compared normalised against ``_authoritative_board_path()``, the session's
        identity: in an IPC-pinned session the SWIG board can be missing, and its own
        board must not read as "another board". Refused:

        - when the loaded board holds changes that are not on disk (auto-save refused
          after a mutation): switching would drop them. Save first, or reload to
          discard;
        - in an IPC-pinned session, for a board other than the one open in KiCad.

        On a switch, ``_board_switch_note`` is set and the dispatcher adds
        ``sessionBoardPath`` and ``boardSwitchWarning`` to the reply. Returns a failure
        reply, else None.
        """
        if command not in self._BOARD_PATH_COMMANDS:
            return None
        board_path = params.get("boardPath")
        if not board_path:
            return None
        target = self._normalize_board_path(board_path)
        current = self._authoritative_board_path()
        if current and target == self._normalize_board_path(current):
            return None
        if not os.path.isfile(str(board_path)):
            return {
                "success": False,
                "message": f"Board file not found: {board_path}",
                "errorDetails": "boardPath must name an existing .kicad_pcb file",
            }
        if getattr(self, "session_backend", None) == "ipc":
            # The GUI owns this session's board; switching boards underneath it is
            # the divergent-state problem of #223. The caller has to open the other
            # project first.
            return {
                "success": False,
                "message": f"{command}: boardPath names a board other than the one open in KiCad",
                "errorDetails": (
                    f"This session is pinned to the board open in KiCad "
                    f"({self.session_board_path}). Call open_project on {board_path} first."
                ),
            }
        # Refuse only for edits that exist nowhere but in memory. A board whose file changed
        # on disk while memory is clean (diskChangedExternally) loses nothing by switching.
        last_auto_save = getattr(self, "_last_auto_save_status", None) or {}
        if current and last_auto_save.get("memChangesUnsaved"):
            return {
                "success": False,
                "message": (
                    f"{command}: the loaded board has changes that are not saved; "
                    f"not switching to {board_path}"
                ),
                "errorDetails": (
                    f"{current} holds edits that exist only in memory (auto-save was refused). "
                    "Loading another board would drop them. Run save_project first to keep them, "
                    "or reload_board / open_project to discard them, then call again."
                ),
            }
        opened = self._handle_open_board({"boardPath": str(board_path)})
        if not opened.get("success"):
            return {
                "success": False,
                "message": f"Failed to load board {board_path}",
                "errorDetails": opened.get("errorDetails") or opened.get("message"),
            }
        logger.info(f"{command}: loaded {board_path} (not the board this session held)")
        self._board_switch_note = {
            "boardPath": opened.get("boardPath", str(board_path)),
            "warning": (
                f"This session now holds {opened.get('boardPath', board_path)}"
                + (f" instead of {current}" if current else "")
                + ": commands without boardPath act on it."
            ),
        }
        return None

    def _reload_stackup_file(self) -> bool:
        """Reload the board after set_stackup_layer writes its file.

        The stackup is not writable through pcbnew, so the command edits the
        ``.kicad_pcb`` directly. Auto-save would then see a foreign change and
        refuse, or save the old in-memory board over the edit. Loading the
        file back makes the following save persist the new stackup.
        """
        path = self._current_board_path()
        if not path:
            return False
        board = self._safe_load_board(path)
        if board is None:
            return False
        self.board = board
        self.project_commands.board = board
        self._update_command_handlers()
        self._record_board_signature()
        return True

    def _safe_load_board(self, path: str) -> Optional[Any]:
        """Load a board from disk, recovering from SWIG dehydration if pcbnew is broken.

        If pcbnew.LoadBoard returns a dehydrated proxy, reload the pcbnew
        module once and retry. Returns the new board, or None if recovery
        is impossible (caller must surface a real failure rather than fake
        success).
        """
        global pcbnew
        try:
            board = pcbnew.LoadBoard(path)
        except Exception as e:
            logger.error(f"LoadBoard({path!r}) raised: {e}")
            return None

        if self._is_board_healthy(board):
            return board

        logger.warning(
            f"LoadBoard({path!r}) returned a dehydrated SWIG proxy; "
            "reloading pcbnew module and retrying"
        )
        try:
            import importlib

            pcbnew = importlib.reload(pcbnew)
        except Exception as e:
            logger.error(f"pcbnew module reload failed: {e}")
            return None

        try:
            board = pcbnew.LoadBoard(path)
        except Exception as e:
            logger.error(f"LoadBoard retry after pcbnew reload failed: {e}")
            return None

        if not self._is_board_healthy(board):
            logger.error(
                "Board still dehydrated after pcbnew reload; SWIG state is "
                "unrecoverable in this process — restart the MCP server"
            )
            return None

        logger.info("Recovered from SWIG dehydration via pcbnew reload")
        return board

    # Schematic command handlers

    def _project_path_from_filename(self, filename: Optional[str]) -> Optional[Path]:
        """Resolve a project directory from a filename param.

        Accepts a .kicad_pro file, a .kicad_pcb file, or a directory.
        """
        if not filename:
            return None
        try:
            p = Path(filename).expanduser()
        except Exception:
            return None
        if p.is_file() or p.suffix in (".kicad_pro", ".kicad_pcb", ".kicad_sch"):
            return p.parent
        return p

    def _refresh_symbol_library_for_project(self, project_path: Optional[Path]) -> None:
        """Rebuild SymbolLibraryCommands' manager so project-scope sym-lib-table
        is visible to subsequent search/list/info calls. No-op if unchanged."""
        if project_path is None:
            return
        self._current_project_path = project_path
        symbol_commands = getattr(self, "symbol_library_commands", None)
        if symbol_commands is None:
            return
        try:
            symbol_commands.use_project(project_path)
        except Exception as e:
            logger.warning(f"Failed to refresh symbol library for project {project_path}: {e}")

    def _refresh_project_context_for_board(self, board_path: str) -> None:
        """Refresh all project-local library context after a board identity change."""
        project_path = self._project_path_from_filename(board_path)
        self._refresh_symbol_library_for_project(project_path)
        self._refresh_footprint_libraries_for_project(project_path)

    def _refresh_footprint_libraries_for_project(self, project_path: Optional[Path]) -> None:
        """Load the project's fp-lib-table (plus the global one) into every
        footprint consumer, so project-local .pretty libraries are visible to
        place_component, get_footprint_info, search_footprints and
        list_library_footprints. open_project / open_board / create_project
        call this; before, only save_as did, so a project's own footprint
        libraries were never found."""
        if project_path is None:
            return
        component_commands = getattr(self, "component_commands", None)
        library_commands = getattr(self, "library_commands", None)
        if component_commands is None or library_commands is None:
            return
        try:
            footprint_library = FootprintLibraryManager(project_path=project_path)
            self.footprint_library = footprint_library
            component_commands.library_manager = footprint_library
            library_commands.library_manager = footprint_library
        except Exception as e:
            logger.warning(f"Failed to refresh footprint libraries for {project_path}: {e}")

    def _handle_open_project(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Wrap project_commands.open_project so project-scope symbol libraries
        become visible to subsequent search_symbols / list_symbol_libraries /
        get_symbol_info calls."""
        result = self.project_commands.open_project(params)
        if result.get("success"):
            project_info = result.get("project") or {}
            project_path = self._project_path_from_filename(
                project_info.get("path") or project_info.get("boardPath") or params.get("filename")
            )
            self._refresh_symbol_library_for_project(project_path)
            self._refresh_footprint_libraries_for_project(project_path)
        return result

    def _handle_create_project(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Wrap project_commands.create_project for the same reason as open_project."""
        result = self.project_commands.create_project(params)
        if result.get("success"):
            project_info = result.get("project") or {}
            project_path = self._project_path_from_filename(
                project_info.get("path")
                or project_info.get("boardPath")
                or params.get("path")
                or params.get("filename")
            )
            self._refresh_symbol_library_for_project(project_path)
            self._refresh_footprint_libraries_for_project(project_path)
        return result

    def _handle_open_board(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Open a .kicad_pcb directly and refresh all in-memory state."""
        board_path = params.get("boardPath") or params.get("path") or params.get("filename")
        if not board_path:
            return {"success": False, "message": "boardPath is required"}
        board_path = str(Path(board_path).expanduser().resolve())
        if not os.path.exists(board_path):
            return {"success": False, "message": f"Board file not found: {board_path}"}
        board = self._safe_load_board(board_path)
        if board is None:
            return {
                "success": False,
                "message": f"Could not load board: {board_path}",
                "errorDetails": "pcbnew.LoadBoard failed or returned an unusable board proxy",
            }
        self.board = board
        self._update_command_handlers()
        self._record_board_signature()
        self._last_auto_save_status = None
        project_path = self._project_path_from_filename(board_path)
        self._refresh_symbol_library_for_project(project_path)
        self._refresh_footprint_libraries_for_project(project_path)
        self._pin_session_backend(self._current_board_path())
        return {
            "success": True,
            "message": f"Opened board: {os.path.basename(board_path)}",
            "boardPath": board_path,
            "sessionBackend": self.session_backend,
            "_backend": self.session_backend,
        }

    def _handle_reload_board(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Reload a board from disk, discarding the current in-memory board."""
        board_path = (
            params.get("boardPath") or params.get("path") or self._authoritative_board_path()
        )
        if not board_path:
            return {"success": False, "message": "No board loaded and no boardPath provided"}
        return self._handle_open_board({"boardPath": board_path})

    def _handle_discard_or_reload(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Discard in-memory state and reload from disk."""
        return self._handle_reload_board(params)

    def _handle_save_board(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Save the loaded board, with the same external-change guard as save_project."""
        save_params: Dict[str, Any] = {
            "forceExternalChanges": params.get("forceExternalChanges", params.get("force", False)),
            "overwrite": params.get("overwrite", False),
        }
        requested_path = params.get("boardPath") or params.get("path")
        # ``board_path`` is set only for a *real* Save As. Callers routinely echo
        # the current board path back into save_board; forwarding that as a
        # ``filename`` turned an ordinary save into a Save As, which the IPC
        # backend rejects (``board.save_as(current, overwrite=False)`` refuses an
        # existing destination) while SWIG silently accepted it. Normalize and
        # compare first so both backends perform a plain save (issue: save to
        # current path must not be Save As).
        board_path = None
        if requested_path:
            destination = str(Path(requested_path).expanduser().resolve())
            current = self._authoritative_board_path()
            if self._normalize_board_path(destination) != self._normalize_board_path(current):
                board_path = destination
                save_params["filename"] = destination

        # Do not call _handle_save_project directly: save_project is IPC-capable,
        # and the dispatcher is the single owner of the session-pinning decision.
        result = self.handle_command("save_project", save_params)
        if result.get("success") and board_path and result.get("_backend") == "ipc":
            # KiCad's API saves a copy and keeps the original open. The session stays
            # with the board KiCad holds; the copy is not what later edits reach.
            if self.session_board_path and self._ipc_board_path_matches(self.session_board_path):
                result["boardPath"] = board_path
                result["sessionBoardPath"] = self.session_board_path
                result.setdefault("warnings", []).append(
                    f"KiCad saved a copy and still has {self.session_board_path} open: later "
                    "commands act on that board. Call open_project to work on the copy."
                )
                return result
        if result.get("success"):
            # An IPC save wrote the GUI's board, not the SWIG fallback. Reload the
            # fallback from the saved file before its signature is recorded below,
            # or the next auto-save writes the stale copy over that file (#598).
            saved_path = board_path or self._authoritative_board_path()
            if result.get("_backend") == "ipc" and saved_path:
                try:
                    reloaded = self._safe_load_board(saved_path)
                except Exception as exc:  # noqa: BLE001 - preserve IPC save success
                    logger.warning(
                        "IPC save succeeded, but SWIG reload failed for %s: %s",
                        saved_path,
                        exc,
                    )
                    reloaded = None
                if reloaded is not None:
                    self.board = reloaded
                    self._update_command_handlers()
                else:
                    # The GUI owns the successfully saved file. Do not retain the
                    # old SWIG board under the session path: that would recreate
                    # the cross-backend divergence this session pin is intended
                    # to prevent.
                    self._clear_swig_board_state()
                    result.setdefault("warnings", []).append(
                        "Board was saved through IPC, but the SWIG fallback "
                        "could not reload the saved file; the stale SWIG fallback "
                        "was cleared"
                    )
            if board_path:
                # Save As changes the board identity. Keep the session pin aligned
                # with the GUI's newly saved board.
                if result.get("_backend") == "ipc":
                    # A successful IPC Save As is itself authoritative evidence
                    # that the GUI owns the destination.  Do not re-probe and
                    # accidentally downgrade a pure-IPC session merely because
                    # the optional open-document query is unavailable.
                    self.session_board_path = self._normalize_board_path(board_path)
                    self.session_backend = "ipc"
                    self._refresh_ipc_board_api()
                else:
                    self._pin_session_backend(board_path)
                self._refresh_project_context_for_board(board_path)
            self._record_board_signature()
            self._last_auto_save_status = None
            result["boardPath"] = board_path or self._authoritative_board_path()
        return result

    def _handle_save_as(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Save the loaded board to a new .kicad_pcb path."""
        board_path = params.get("boardPath") or params.get("path") or params.get("filename")
        if not board_path:
            return {"success": False, "message": "boardPath is required"}
        return self._handle_save_board(
            {
                "boardPath": board_path,
                "overwrite": params.get("overwrite", False),
                "forceExternalChanges": params.get(
                    "forceExternalChanges", params.get("force", False)
                ),
            }
        )

    def _handle_is_dirty(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Report MCP's known disk/memory save state."""
        self._connect_ipc_if_kicad_started()
        board_path = params.get("boardPath") or self._authoritative_board_path()
        state = self._dirty_state(board_path)
        return {"success": True, "boardPath": board_path, **state}

    def _ipc_batch_move_components(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.ipc_batch_move import batch_move

        pinned = getattr(self, "session_board_path", None)
        if pinned and not self._ipc_board_path_matches(pinned):
            return {
                "success": False,
                "message": "The live PCB does not match the pinned board; no batch applied",
            }
        try:
            board = self.ipc_board_api._get_board()
        except Exception as exc:
            return {"success": False, "message": "Cannot access live PCB", "errorDetails": str(exc)}
        return batch_move(board, params)

    def _handle_batch_move_components(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """File-mode batch move with the external-edit save guard."""
        if getattr(self, "use_ipc", False) and self._session_allows_ipc():
            return {"success": False, "message": "Live board API unavailable; no batch applied"}

        save = bool(params.get("save", True)) and not bool(params.get("dryRun", False))
        board_path = self._authoritative_board_path()
        if save:
            dirty = self._dirty_state(board_path)
            if dirty.get("diskChangedExternally"):
                return {
                    "success": False,
                    "message": (
                        "Refusing batch move: the on-disk board changed externally. "
                        "Reload the board before applying new placement."
                    ),
                    "boardPath": board_path,
                    "diskChangedExternally": True,
                }
        call_params = dict(params)
        call_params["_deferSave"] = True
        result = self.component_commands.batch_move_components(call_params)
        if result.get("success") and save:
            save_status = self._auto_save_board()
            self._last_auto_save_status = save_status
            result["autoSave"] = save_status
            result["saved"] = bool(save_status.get("saved"))
            if not save_status.get("saved"):
                result.setdefault("warnings", []).append(
                    save_status.get("warning") or save_status.get("error") or "Batch move not saved"
                )
        return result

    def _handle_create_board_from_schematic(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Create a fresh board file, then sync schematic footprints/nets into it."""
        schematic_path = params.get("schematicPath")
        board_path = params.get("boardPath")
        if not schematic_path:
            return {"success": False, "message": "schematicPath is required"}
        schematic_path = str(Path(schematic_path).expanduser().resolve())
        if not os.path.exists(schematic_path):
            return {"success": False, "message": f"Schematic not found: {schematic_path}"}
        if not board_path:
            board_path = str(Path(schematic_path).with_suffix(".kicad_pcb"))
        board_path = str(Path(board_path).expanduser().resolve())
        if os.path.exists(board_path) and not params.get("overwrite", False):
            return {
                "success": False,
                "message": f"Board already exists: {board_path}",
                "errorDetails": "Pass overwrite=true to replace it",
            }
        try:
            Path(board_path).parent.mkdir(parents=True, exist_ok=True)
            board = pcbnew.BOARD()
            board.SetFileName(board_path)
            board.GetTitleBlock().SetTitle(Path(board_path).stem)
            pcbnew.SaveBoard(board_path, board)
            self.board = board
            self._update_command_handlers()
            self._record_board_signature()
            # Replacing self.board also replaces the board identity owned by
            # this session. Re-pin immediately so a prior IPC pin cannot route
            # later commands to the GUI's old board if schematic sync fails.
            self._pin_session_backend(self._current_board_path())
            sync = self._handle_sync_schematic_to_board(
                {"schematicPath": schematic_path, "boardPath": board_path}
            )
            if not sync.get("success"):
                return sync
            self._record_board_signature()
            return {
                "success": True,
                "message": "Created board from schematic",
                "schematicPath": schematic_path,
                "boardPath": board_path,
                "sync": sync,
            }
        except Exception as e:
            logger.error(f"Error creating board from schematic: {e}")
            return {
                "success": False,
                "message": "Failed to create board from schematic",
                "errorDetails": str(e),
            }

    def _clear_project_state(self) -> None:
        """Drop the in-memory board (SWIG + IPC) and reset all per-project session
        state, returning the interface to its just-initialized, no-project state.

        Symmetric with the state that open_project / create_project establish, so
        a subsequent open/create starts from a clean slate (issue #225).
        """
        self._clear_swig_board_state()
        self.ipc_board_api = None
        self.session_backend = None
        self.session_board_path = None
        self.project_filename = None
        self._current_project_path = None

    def _handle_save_project(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Save the project, refusing to clobber external file edits (issue #244).

        The auto-save path has refused divergent overwrites since the disk
        signature was introduced, but the explicit save_project tool wrote
        unconditionally: an edit made directly to the .kicad_pcb after the MCP
        loaded it (e.g. a manual net-name patch after a Freerouting import) was
        silently destroyed, and the dispatcher then re-recorded the signature,
        blessing the clobber. Now the same content check guards this path.

        params:
          filename (str, optional): save to a new location. Saving to a path
            other than the loaded board file is an explicit destination choice
            and is never blocked by the divergence guard.
          forceExternalChanges (bool, default False): overwrite the loaded board
            file even if its on-disk contents changed externally since load.
            ``force`` remains a backwards-compatible alias.
          overwrite (bool, default False): allow a distinct existing Save As
            destination to be replaced.
        """
        board_path = self._authoritative_board_path()
        filename = params.get("filename") or params.get("path")
        call_params = dict(params)
        if filename:
            call_params["filename"] = filename
            call_params.pop("path", None)
        force_external_changes = bool(
            params.get("forceExternalChanges", params.get("force", False))
        )
        saving_to_loaded_file = board_path is not None and (
            not filename
            or self._normalize_board_path(str(Path(filename).expanduser().resolve()))
            == self._normalize_board_path(board_path)
        )
        if filename and saving_to_loaded_file:
            # Saving to the path already loaded is an ordinary save, not a Save
            # As. Drop the destination so neither backend applies "destination
            # already exists" semantics to the board's own file.
            call_params.pop("filename", None)
            call_params.pop("path", None)
            filename = None

        if saving_to_loaded_file and not force_external_changes:
            dirty = self._dirty_state(board_path)
            if dirty.get("diskChangedExternally"):
                return {
                    "success": False,
                    "message": (
                        "Refusing to save: the on-disk board file's contents "
                        "changed externally since this MCP session loaded it, and "
                        "saving would overwrite those changes. Reload the project "
                        "via open_project to pick up the external edits (then "
                        "re-apply in-memory changes), or pass force=true to "
                        "overwrite the file anyway."
                    ),
                    "boardPath": board_path,
                    "diskChangedExternally": True,
                }

        return self.project_commands.save_project(call_params)

    def _handle_close_project(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Close the currently loaded project (issue #225).

        Symmetric counterpart to open_project / create_project: optionally save,
        then drop the in-memory board (SWIG + IPC) and clear all session state so
        the agent can orchestrate file-based edits without the MCP holding a
        board that a later save could clobber.

        params:
          save (bool, default True): save the board to disk before closing. If
            the save fails, the close is refused so work is never silently lost.
            When False and the board has unsaved changes, the close proceeds but
            the response warns that in-memory changes were discarded.
        """
        save = params.get("save", True)
        board_path = self._authoritative_board_path()
        loaded = board_path is not None or self.board is not None

        if not loaded:
            # Idempotent: nothing to close. Still scrub any lingering state.
            self._clear_project_state()
            return {
                "success": True,
                "message": "No project was loaded; nothing to close",
                "closed": False,
                "saved": False,
            }

        warnings = []
        saved = False
        saved_path = None

        save_backend = None
        if save:
            try:
                # The dispatcher exclusively owns IPC/SWIG selection. Calling
                # _handle_save_project directly here would bypass the session pin
                # and could save a stale SWIG fallback over the live GUI board.
                save_result = self.handle_command(
                    "save_project",
                    {
                        "forceExternalChanges": params.get(
                            "forceExternalChanges", params.get("force", False)
                        )
                    },
                )
            except Exception as e:  # noqa: BLE001 - surfaced to caller below
                logger.error("close_project: save failed: %s", e)
                return {
                    "success": False,
                    "message": "Refusing to close: saving the project failed",
                    "errorDetails": str(e),
                    "closed": False,
                    "saved": False,
                }
            if not save_result.get("success"):
                return {
                    "success": False,
                    "message": "Refusing to close: saving the project failed",
                    "errorDetails": save_result.get("errorDetails") or save_result.get("message"),
                    "closed": False,
                    "saved": False,
                }
            saved = True
            save_backend = save_result.get("_backend")
            saved_path = (
                save_result.get("boardPath")
                or (save_result.get("project") or {}).get("path")
                or board_path
            )
        elif not save:
            dirty = self._dirty_state(board_path)
            if dirty.get("dirty"):
                warnings.append(
                    "Project closed without saving (save=False); in-memory changes "
                    "since the last save were discarded."
                )

        closed_path = board_path or self.session_board_path
        self._clear_project_state()

        result: Dict[str, Any] = {
            "success": True,
            "message": (
                f"Closed project: {Path(closed_path).name}" if closed_path else "Closed project"
            ),
            "closed": True,
            "saved": saved,
        }
        if saved_path:
            result["savedPath"] = saved_path
        if warnings:
            result["warnings"] = warnings
        if save_backend:
            result["_backend"] = save_backend
            result["_realtime"] = save_backend == "ipc"
        return result

    def _handle_place_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """The dispatcher switches file boards through _load_board_named_by_params."""
        board_path = params.get("boardPath")
        if board_path:
            if self._normalize_board_path(board_path) != self._normalize_board_path(
                self._current_board_path()
            ):
                return {"success": False, "message": "Placement target differs from loaded PCB"}
            self._refresh_project_context_for_board(board_path)

        return self.component_commands.place_component(params)

    # Built-in property names that have dedicated parameters and cannot be removed
    # via the generic removeProperties path. They are also written by KiCad on every
    # save, so deleting them produces an invalid schematic.
    _PROTECTED_PROPERTY_FIELDS = frozenset({"Reference", "Value", "Footprint", "Datasheet"})

    def _set_property_in_block(
        self,
        block: str,
        name: str,
        spec: Dict[str, Any],
        default_position: Tuple[float, float],
    ) -> Tuple[str, str]:
        """Add or update a property within a placed-symbol block.

        Args:
            block: The full text of the (symbol ...) block.
            name: Property name (e.g. "MPN", "Manufacturer").
            spec: Dict that may contain keys: value, x, y, angle, hide, fontSize,
                justify.  ``justify`` is a space-separated string of KiCad
                alignment keywords (e.g. "left", "right top"). "center" removes
                the directive (KiCad default).
            default_position: (x, y) of the parent symbol — used as the default
                location for newly-created properties so the field is anchored
                near the component, not at (0, 0).

        Returns:
            Tuple of (new_block_text, action_taken) where action is "added" or "updated".
        """
        import re

        new_value = spec.get("value")
        new_x = spec.get("x")
        new_y = spec.get("y")
        new_angle = spec.get("angle")
        new_hide = spec.get("hide")
        new_justify = spec.get("justify")
        font_size = spec.get("fontSize", 1.27)

        existing_match = re.search(
            r'\(property\s+"' + re.escape(name) + r'"\s+"',
            block,
        )

        if existing_match:
            # Property exists — patch value / position / hide in place
            if new_value is not None:
                escaped = self._escape_sexpr_string(str(new_value))
                block = re.sub(
                    r'(\(property\s+"' + re.escape(name) + r'"\s+)' + QUOTED_VALUE_SKIP,
                    lambda m: f'{m.group(1)}"{escaped}"',
                    block,
                    count=1,
                )

            if new_x is not None or new_y is not None or new_angle is not None:
                pos_match = re.search(
                    r'(\(property\s+"'
                    + re.escape(name)
                    + r'"\s+'
                    + QUOTED_VALUE_SKIP
                    + r"\s+\(at\s+)([\d\.\-]+)\s+([\d\.\-]+)\s+([\d\.\-]+)(\s*\))",
                    block,
                )
                if pos_match:
                    cx = new_x if new_x is not None else float(pos_match.group(2))
                    cy = new_y if new_y is not None else float(pos_match.group(3))
                    ca = new_angle if new_angle is not None else float(pos_match.group(4))
                    block = (
                        block[: pos_match.start()]
                        + pos_match.group(1)
                        + f"{cx} {cy} {ca}"
                        + pos_match.group(5)
                        + block[pos_match.end() :]
                    )

            if new_hide is not None:
                block = self._set_hide_on_property(block, name, bool(new_hide))

            if new_justify is not None:
                block = self._set_justify_on_property(block, name, str(new_justify))

            return block, "updated"

        # Property does not exist — append a new one after the last existing property
        if new_value is None:
            # Adding a brand-new property requires at least a value
            raise ValueError(
                f"Property '{name}' does not exist on this component yet — supply a value to create it"
            )

        cx = new_x if new_x is not None else default_position[0]
        cy = new_y if new_y is not None else default_position[1]
        ca = new_angle if new_angle is not None else 0
        # New properties default to hidden (BOM/sourcing data normally has no
        # visible footprint on the schematic canvas).
        hide_str = "(hide yes)" if (new_hide is None or new_hide) else "(hide no)"
        escaped = self._escape_sexpr_string(str(new_value))
        escaped_name = self._escape_sexpr_string(str(name))

        # Build optional (justify ...) token for the effects block.
        justify_str = ""
        if new_justify is not None:
            tokens = str(new_justify).strip().split()
            if not all(t == "center" for t in tokens):
                justify_str = f" (justify {str(new_justify).strip()})"

        new_prop = (
            f'    (property "{escaped_name}" "{escaped}" (at {cx} {cy} {ca})\n'
            f"      (effects (font (size {font_size} {font_size})){justify_str} {hide_str})\n"
            f"    )"
        )

        # Find the last existing property block and insert immediately after it.
        last_prop_end = -1
        for m in re.finditer(r'\(property\s+"', block):
            end = self._find_matching_paren(block, m.start())
            if end > last_prop_end:
                last_prop_end = end

        if last_prop_end < 0:
            # No properties at all — insert just before the closing paren of the symbol
            block_close = block.rfind(")")
            if block_close < 0:
                raise ValueError("Malformed symbol block: no closing paren")
            block = block[:block_close] + "\n" + new_prop + "\n  " + block[block_close:]
        else:
            block = block[: last_prop_end + 1] + "\n" + new_prop + block[last_prop_end + 1 :]

        return block, "added"

    def _set_hide_on_property(self, block: str, name: str, hide: bool) -> str:
        """Set the (hide yes|no) flag on a named property's effects clause.

        Handles three pre-existing forms:
            (effects (font (size 1.27 1.27)))                   — no hide flag
            (effects (font (size 1.27 1.27)) hide)              — legacy bare token
            (effects (font (size 1.27 1.27)) (hide yes|no))     — KiCad 9 form
        """
        import re

        prop_match = re.search(
            r'\(property\s+"' + re.escape(name) + r'"',
            block,
        )
        if not prop_match:
            return block
        prop_start = prop_match.start()
        prop_end = self._find_matching_paren(block, prop_start)
        if prop_end < 0:
            return block

        # Locate the (effects ...) clause inside the property
        prop_segment = block[prop_start : prop_end + 1]
        eff_match = re.search(r"\(effects\b", prop_segment)
        if not eff_match:
            return block
        eff_start = prop_start + eff_match.start()
        eff_end = self._find_matching_paren(block, eff_start)
        if eff_end < 0:
            return block

        eff_inner = block[eff_start + 1 : eff_end]  # 'effects (font ...) ...'
        eff_inner = re.sub(r"\s*\(hide\s+(yes|no)\)", "", eff_inner)
        eff_inner = re.sub(r"\s+hide\b(?!\s+(yes|no))", "", eff_inner)
        eff_inner = eff_inner.rstrip() + f' (hide {"yes" if hide else "no"})'

        new_effects = "(" + eff_inner + ")"
        return block[:eff_start] + new_effects + block[eff_end + 1 :]

    def _set_justify_on_property(self, block: str, name: str, justify: str) -> str:
        """Set or clear the (justify ...) directive on a named property's effects clause.

        ``justify`` is a space-separated string of KiCad alignment keywords:
            horizontal: "left" | "right" | "center"
            vertical:   "top"  | "bottom" | "center"
        Any combination of one or two tokens is accepted, e.g. "left", "right top".
        Passing "center" (the KiCad default) removes the (justify ...) directive
        entirely, which is how KiCad represents centered alignment.

        Handles effects clauses that already contain a (justify ...) token, and
        those that do not.
        """
        import re

        prop_match = re.search(
            r'\(property\s+"' + re.escape(name) + r'"',
            block,
        )
        if not prop_match:
            return block
        prop_start = prop_match.start()
        prop_end = self._find_matching_paren(block, prop_start)
        if prop_end < 0:
            return block

        prop_segment = block[prop_start : prop_end + 1]
        eff_match = re.search(r"\(effects\b", prop_segment)
        if not eff_match:
            return block
        eff_start = prop_start + eff_match.start()
        eff_end = self._find_matching_paren(block, eff_start)
        if eff_end < 0:
            return block

        eff_inner = block[eff_start + 1 : eff_end]  # 'effects (font ...) ...'
        # Remove any pre-existing (justify ...) token
        eff_inner = re.sub(r"\s*\(justify\b[^)]*\)", "", eff_inner)
        # "center" is the KiCad default — omitting the directive means centered
        tokens = justify.strip().split()
        is_center_only = all(t == "center" for t in tokens)
        if not is_center_only:
            eff_inner = eff_inner.rstrip() + f" (justify {justify.strip()})"

        new_effects = "(" + eff_inner + ")"
        return block[:eff_start] + new_effects + block[eff_end + 1 :]

    def _remove_property_from_block(self, block: str, name: str) -> Tuple[str, bool]:
        """Remove a property from the symbol block. Returns (new_block, removed_bool)."""
        import re

        m = re.search(r'\(property\s+"' + re.escape(name) + r'"\s+"', block)
        if not m:
            return block, False
        start = m.start()
        end = self._find_matching_paren(block, start)
        if end < 0:
            return block, False

        # Trim surrounding whitespace (leading newline + indent) so the resulting
        # file does not develop blank lines after every removal.
        trim_start = start
        while trim_start > 0 and block[trim_start - 1] in (" ", "\t"):
            trim_start -= 1
        if trim_start > 0 and block[trim_start - 1] == "\n":
            trim_start -= 1
        return block[:trim_start] + block[end + 1 :], True

    def _handle_find_unconnected_pins(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List component pins with no wire/label/power symbol touching them"""
        logger.info("Finding unconnected pins")
        try:
            from commands.schematic_analysis import find_unconnected_pins

            schematic_path = params.get("schematicPath")
            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            result = find_unconnected_pins(schematic_path)
            return {"success": True, **result}
        except ImportError:
            return {
                "success": False,
                "message": "schematic_analysis module not available",
            }
        except Exception as e:
            logger.error(f"Error finding unconnected pins: {e}")
            return {"success": False, "message": str(e)}

    # ------------------------------------------------------------------ #
    #  Footprint handlers                                                  #
    # ------------------------------------------------------------------ #

    def _handle_create_footprint(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new .kicad_mod footprint file in a .pretty library."""
        logger.info(f"create_footprint: {params.get('name')} in {params.get('libraryPath')}")
        try:
            creator = FootprintCreator()
            return creator.create_footprint(
                library_path=params.get("libraryPath", ""),
                name=params.get("name", ""),
                description=params.get("description", ""),
                tags=params.get("tags", ""),
                pads=params.get("pads", []),
                courtyard=params.get("courtyard"),
                silkscreen=params.get("silkscreen"),
                fab_layer=params.get("fabLayer"),
                ref_position=params.get("refPosition"),
                value_position=params.get("valuePosition"),
                overwrite=params.get("overwrite", False),
            )
        except Exception as e:
            logger.error(f"create_footprint error: {e}")
            return {"success": False, "message": str(e)}

    def _handle_create_footprint_from_image(self, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from commands.image_import import create_footprint_from_image

            return create_footprint_from_image(
                image_path=params.get("imagePath", ""),
                library_path=params.get("libraryPath", ""),
                name=params.get("name", ""),
                width=params.get("width", 0),
                threshold=params.get("threshold", 128),
                invert=params.get("invert", False),
                layer=params.get("layer", "F.SilkS"),
                overwrite=params.get("overwrite", False),
            )
        except Exception as e:
            logger.error(f"create_footprint_from_image error: {e}")
            return {"success": False, "message": str(e)}

    def _handle_add_footprint_3d_model(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add or replace a 3D model (model ...) block in a .kicad_mod file."""
        logger.info(
            f"add_footprint_3d_model: {params.get('modelPath')} -> {params.get('footprintPath')}"
        )
        try:
            creator = FootprintCreator()
            return creator.add_3d_model(
                footprint_path=params.get("footprintPath", ""),
                model_path=params.get("modelPath", ""),
                offset=params.get("offset"),
                scale=params.get("scale"),
                rotate=params.get("rotate"),
                replace=params.get("replace", True),
            )
        except Exception as e:
            logger.error(f"add_footprint_3d_model error: {e}")
            return {"success": False, "message": str(e)}

    def _handle_import_3d_model(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Copy a 3D model into the project's *.3dshapes and return a ${KIPRJMOD} path."""
        logger.info(
            f"import_3d_model: {params.get('modelPath')} -> project {params.get('projectPath')}"
        )
        try:
            creator = FootprintCreator()
            return creator.import_3d_model(
                model_path=params.get("modelPath", ""),
                project_path=params.get("projectPath", ""),
                library_dir=params.get("libraryDir"),
                new_name=params.get("newName"),
                overwrite=params.get("overwrite", False),
            )
        except Exception as e:
            logger.error(f"import_3d_model error: {e}")
            return {"success": False, "message": str(e)}

    def _handle_add_component_3d_model(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a 3D model to a placed footprint on the board.

        Prefers the live IPC path; if IPC is unavailable this returns a clear
        message (live board editing requires KiCAD running with the IPC API).
        """
        if self.use_ipc and getattr(self, "ipc_board_api", None) and self._session_allows_ipc():
            return self._ipc_add_component_3d_model(params)
        return {
            "success": False,
            "message": (
                "add_component_3d_model requires the live IPC backend "
                "(KiCAD running with Preferences > Plugins > Enable IPC API Server). "
                "To edit a library footprint file instead, use add_footprint_3d_model."
            ),
        }

    def _handle_edit_footprint_pad(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Edit an existing pad in a .kicad_mod file."""
        logger.info(
            f"edit_footprint_pad: pad {params.get('padNumber')} in {params.get('footprintPath')}"
        )
        try:
            creator = FootprintCreator()
            return creator.edit_footprint_pad(
                footprint_path=params.get("footprintPath", ""),
                pad_number=str(params.get("padNumber", "1")),
                size=params.get("size"),
                at=params.get("at"),
                drill=params.get("drill"),
                shape=params.get("shape"),
            )
        except Exception as e:
            logger.error(f"edit_footprint_pad error: {e}")
            return {"success": False, "error": str(e)}

    def _handle_list_footprint_libraries(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List .pretty footprint libraries and their contents."""
        logger.info("list_footprint_libraries")
        try:
            creator = FootprintCreator()
            return creator.list_footprint_libraries(search_paths=params.get("searchPaths"))
        except Exception as e:
            logger.error(f"list_footprint_libraries error: {e}")
            return {"success": False, "error": str(e)}

    def _handle_register_footprint_library(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Register a .pretty library in KiCAD's fp-lib-table."""
        logger.info(f"register_footprint_library: {params.get('libraryPath')}")
        try:
            creator = FootprintCreator()
            return creator.register_footprint_library(
                library_path=params.get("libraryPath", ""),
                library_name=params.get("libraryName"),
                description=params.get("description", ""),
                scope=params.get("scope", "project"),
                project_path=params.get("projectPath"),
            )
        except Exception as e:
            logger.error(f"register_footprint_library error: {e}")
            return {"success": False, "error": str(e)}

    # ------------------------------------------------------------------ #
    #  Symbol creator handlers                                             #
    # ------------------------------------------------------------------ #

    def _handle_create_symbol(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new symbol in a .kicad_sym library."""
        logger.info(f"create_symbol: {params.get('name')} in {params.get('libraryPath')}")
        try:
            creator = SymbolCreator()
            return creator.create_symbol(
                library_path=params.get("libraryPath", ""),
                name=params.get("name", ""),
                reference_prefix=params.get("referencePrefix", "U"),
                description=params.get("description", ""),
                keywords=params.get("keywords", ""),
                datasheet=params.get("datasheet", "~"),
                footprint=params.get("footprint", ""),
                in_bom=params.get("inBom", True),
                on_board=params.get("onBoard", True),
                pins=params.get("pins", []),
                rectangles=params.get("rectangles", []),
                polylines=params.get("polylines", []),
                overwrite=params.get("overwrite", False),
            )
        except Exception as e:
            logger.error(f"create_symbol error: {e}")
            return {"success": False, "error": str(e)}

    def _handle_delete_symbol(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Delete a symbol from a .kicad_sym library."""
        logger.info(f"delete_symbol: {params.get('name')} from {params.get('libraryPath')}")
        try:
            creator = SymbolCreator()
            return creator.delete_symbol(
                library_path=params.get("libraryPath", ""),
                name=params.get("name", ""),
            )
        except Exception as e:
            logger.error(f"delete_symbol error: {e}")
            return {"success": False, "error": str(e)}

    def _handle_list_symbols_in_library(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List all symbols in a .kicad_sym file."""
        logger.info(f"list_symbols_in_library: {params.get('libraryPath')}")
        try:
            creator = SymbolCreator()
            return creator.list_symbols(
                library_path=params.get("libraryPath", ""),
            )
        except Exception as e:
            logger.error(f"list_symbols_in_library error: {e}")
            return {"success": False, "error": str(e)}

    def _handle_register_symbol_library(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Register a .kicad_sym library in KiCAD's sym-lib-table."""
        logger.info(f"register_symbol_library: {params.get('libraryPath')}")
        try:
            creator = SymbolCreator()
            return creator.register_symbol_library(
                library_path=params.get("libraryPath", ""),
                library_name=params.get("libraryName"),
                description=params.get("description", ""),
                scope=params.get("scope", "project"),
                project_path=params.get("projectPath"),
            )
        except Exception as e:
            logger.error(f"register_symbol_library error: {e}")
            return {"success": False, "error": str(e)}

    def _handle_add_no_connect(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a no-connect flag (X marker) to an unconnected pin in the schematic."""
        logger.info("Adding no-connect flag to schematic")
        try:
            from pathlib import Path

            from commands.pin_locator import PinLocator
            from commands.wire_manager import WireManager

            schematic_path = params.get("schematicPath")
            position = params.get("position")
            component_ref = params.get("componentRef")
            pin_number = params.get("pinNumber")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}

            # Snap to pin endpoint when componentRef + pinNumber are provided
            snapped_to_pin = None
            if component_ref and pin_number is not None:
                locator = PinLocator()
                pin_loc = locator.get_pin_location(
                    Path(schematic_path), component_ref, str(pin_number)
                )
                if pin_loc is None:
                    return {
                        "success": False,
                        "message": f"Could not locate pin {pin_number} on {component_ref}",
                    }
                position = pin_loc
                snapped_to_pin = {"component": component_ref, "pin": str(pin_number)}
            elif position is None:
                return {
                    "success": False,
                    "message": "Provide either position [x, y] or componentRef + pinNumber",
                }

            success = WireManager.add_no_connect(Path(schematic_path), position)
            if success:
                result = {
                    "success": True,
                    "message": f"Added no-connect flag at {position}",
                    "actual_position": position,
                }
                if snapped_to_pin:
                    result["snapped_to_pin"] = snapped_to_pin
                return result
            else:
                return {"success": False, "message": "Failed to add no-connect flag"}

        except Exception as e:
            import traceback

            logger.error(f"Error adding no-connect: {e}")
            return {
                "success": False,
                "message": str(e),
                "errorDetails": traceback.format_exc(),
            }

    def _handle_connect_to_net(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Connect a component pin to a named net using wire stub and label,
        and also assign the net to the corresponding pad on the PCB board so
        that save_project persists the net (pcbnew.SaveBoard only writes nets
        that are referenced by at least one board element).
        """
        logger.info("Connecting component pin to net")
        try:
            from pathlib import Path

            schematic_path = params.get("schematicPath")
            component_ref = params.get("componentRef")
            pin_name = params.get("pinName")
            net_name = params.get("netName")

            if not all([schematic_path, component_ref, pin_name, net_name]):
                return {"success": False, "message": "Missing required parameters"}

            # Use ConnectionManager with new WireManager integration
            result = ConnectionManager.connect_to_net(
                Path(schematic_path), component_ref, pin_name, net_name
            )

            # Also assign the net to the pad on the PCB board
            if self.board and isinstance(result, dict) and result.get("success"):
                try:
                    if self._assign_net_to_pad(component_ref, pin_name, net_name):
                        msg = result.get("message", "")
                        result["message"] = (msg + " (PCB pad also updated)").strip()
                except Exception as pcb_err:
                    logger.warning(f"Could not assign net to PCB pad: {pcb_err}")

            return result
        except Exception as e:
            logger.error(f"Error connecting to net: {str(e)}")
            import traceback

            logger.error(traceback.format_exc())
            return {
                "success": False,
                "message": str(e),
                "errorDetails": traceback.format_exc(),
            }

    def _handle_connect_passthrough(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Connect all pins of source connector to matching pins of target connector"""
        logger.info("Connecting passthrough between two connectors")
        try:
            from pathlib import Path

            schematic_path = params.get("schematicPath")
            source_ref = params.get("sourceRef")
            target_ref = params.get("targetRef")
            net_prefix = params.get("netPrefix", "PIN")
            pin_offset = int(params.get("pinOffset", 0))

            if not all([schematic_path, source_ref, target_ref]):
                return {
                    "success": False,
                    "message": "Missing required parameters: schematicPath, sourceRef, targetRef",
                }

            result = ConnectionManager.connect_passthrough(
                Path(schematic_path), source_ref, target_ref, net_prefix, pin_offset
            )

            # Also assign nets to PCB pads for each successfully connected pin
            pcb_assigned = 0
            if self.board:
                import re as _re

                for conn_info in result.get("connected", []):
                    # Expected format: "{src_ref}/{pin} <-> {tgt_ref}/{pin} [{net}]"
                    try:
                        parts = conn_info.split(" <-> ")
                        if len(parts) != 2:
                            continue
                        src_part = parts[0]
                        rest = parts[1]
                        bracket_match = _re.search(r"\[(.+)\]", rest)
                        tgt_part = rest.split(" [")[0] if " [" in rest else rest
                        net_name = bracket_match.group(1) if bracket_match else None
                        if not net_name:
                            continue

                        src_ref_pin = src_part.split("/")
                        tgt_ref_pin = tgt_part.split("/")
                        if len(src_ref_pin) == 2 and self._assign_net_to_pad(
                            src_ref_pin[0], src_ref_pin[1], net_name
                        ):
                            pcb_assigned += 1
                        if len(tgt_ref_pin) == 2 and self._assign_net_to_pad(
                            tgt_ref_pin[0], tgt_ref_pin[1], net_name
                        ):
                            pcb_assigned += 1
                    except Exception as parse_err:
                        logger.debug(
                            f"Could not parse passthrough result for PCB assignment: {parse_err}"
                        )

            n_ok = len(result["connected"])
            n_fail = len(result["failed"])
            msg = f"Passthrough complete: {n_ok} connected, {n_fail} failed"
            if pcb_assigned:
                msg += f" ({pcb_assigned} PCB pads updated)"
            return {
                "success": n_fail == 0,
                "message": msg,
                "connected": result["connected"],
                "failed": result["failed"],
            }
        except Exception as e:
            logger.error(f"Error in connect_passthrough: {str(e)}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    def _assign_net_to_pad(self, component_ref: str, pin_name: str, net_name: str) -> bool:
        """Assign a net to a specific pad on the PCB board.

        Ensures the net exists on the board and sets it on the matching pad.
        Needed because pcbnew.SaveBoard() drops nets that are not referenced
        by any board element (pad/track/via/zone).
        Returns True if the pad was found and updated.
        """
        board = self.board
        if not board:
            return False

        netinfo = board.GetNetInfo()
        nets_map = netinfo.NetsByName()
        if not nets_map.has_key(net_name):
            net_item = pcbnew.NETINFO_ITEM(board, net_name)
            board.Add(net_item)
            netinfo = board.GetNetInfo()
            nets_map = netinfo.NetsByName()

        if not nets_map.has_key(net_name):
            logger.warning(f"Net '{net_name}' could not be created on board")
            return False

        net_obj = nets_map[net_name]

        for fp in board.GetFootprints():
            if fp.GetReference() == component_ref:
                for pad in fp.Pads():
                    if str(pad.GetNumber()) == str(pin_name):
                        pad.SetNet(net_obj)
                        logger.info(
                            f"Assigned net '{net_name}' to pad {component_ref}/{pin_name} on PCB"
                        )
                        return True
                logger.warning(f"Pad '{pin_name}' not found on footprint '{component_ref}'")
                return False

        logger.warning(f"Footprint '{component_ref}' not found on board")
        return False

    def _handle_get_net_connections(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get all connections for a named net"""
        logger.info("Getting net connections")
        try:
            from commands.wire_connectivity import get_connections_for_net

            schematic_path = params.get("schematicPath")
            net_name = params.get("netName")

            if not all([schematic_path, net_name]):
                return {"success": False, "message": "Missing required parameters"}

            try:
                schematic = SchematicManager.load_schematic(schematic_path)
            except SchematicLoadError as e:
                return e.to_response()

            connections = get_connections_for_net(schematic, schematic_path, net_name)
            return {"success": True, "connections": connections}
        except Exception as e:
            logger.error(f"Error getting net connections: {str(e)}")
            return {"success": False, "message": str(e)}

    def _handle_get_net_at_point(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Return the net name at a given (x, y) coordinate, or null if none found."""
        logger.info("Getting net at point")
        try:
            from commands.wire_connectivity import get_net_at_point

            schematic_path = params.get("schematicPath")
            if not schematic_path:
                return {"success": False, "message": "Missing required parameter: schematicPath"}

            x = params.get("x")
            y = params.get("y")
            if x is None or y is None:
                return {"success": False, "message": "Missing required parameters: x and y"}

            try:
                x, y = float(x), float(y)
            except (TypeError, ValueError):
                return {"success": False, "message": "Parameters x and y must be numeric"}

            try:
                schematic = SchematicManager.load_schematic(schematic_path)
            except SchematicLoadError as e:
                return e.to_response()

            result = get_net_at_point(schematic, schematic_path, x, y)
            return {"success": True, **result}

        except Exception as e:
            logger.error(f"Error getting net at point: {str(e)}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    # ------------------------------------------------------------------
    # kicad-cli helper shared by netlist handlers
    # ------------------------------------------------------------------

    @staticmethod
    def _find_kicad_cli_static() -> Optional[str]:
        """Return path to kicad-cli executable, or None.

        Delegates to the centralized resolver (env override -> interpreter-adjacent ->
        PATH -> known install dirs) so kicad-cli is found even when KiCad's bin/ is not
        on PATH (the default on Windows).
        """
        return resolve_kicad_cli()

    # ------------------------------------------------------------------

    def _handle_export_netlist(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export netlist to a file using kicad-cli."""
        import subprocess

        logger.info("Exporting netlist via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_path = params.get("outputPath")
            fmt = params.get("format", "KiCad")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            fmt_map = {
                "KiCad": "kicadxml",
                "Spice": "spice",
                "Cadstar": "cadstar",
                "OrcadPCB2": "orcadpcb2",
            }
            cli_format = fmt_map.get(fmt, "kicadxml")

            Path(output_path).resolve().parent.mkdir(parents=True, exist_ok=True)

            cmd = [
                kicad_cli,
                "sch",
                "export",
                "netlist",
                "--format",
                cli_format,
                "--output",
                output_path,
                schematic_path,
            ]
            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode == 0:
                return {"success": True, "outputPath": output_path, "format": fmt}
            else:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): {result.stderr.strip()}",
                }

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 60 seconds"}
        except Exception as e:
            logger.error(f"Error exporting netlist: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_gerbers(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Plot multiple Gerbers for a PCB via kicad-cli (`pcb export gerbers`).

        Exposes the full Plot-dialog option set. Reads the board from disk, so it
        reflects the last *saved* state of the .kicad_pcb. Pass ``boardPath`` to
        target a specific file; otherwise the current board path is used.
        """
        import subprocess

        logger.info("Exporting Gerbers via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_dir = params.get("outputDir")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_dir:
                return {"success": False, "message": "outputDir is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_dir = str(Path(output_dir).expanduser().resolve())
            Path(output_dir).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "gerbers", "--output", output_dir]

            # Layer selection (accept list or comma string)
            layers = params.get("layers")
            if layers:
                cmd += ["--layers", ",".join(layers) if isinstance(layers, list) else str(layers)]
            common_layers = params.get("commonLayers")
            if common_layers:
                cmd += [
                    "--common-layers",
                    (
                        ",".join(common_layers)
                        if isinstance(common_layers, list)
                        else str(common_layers)
                    ),
                ]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            # Boolean flags (omit to leave at kicad-cli default)
            flag_map = {
                "excludeRefdes": "--exclude-refdes",
                "excludeValue": "--exclude-value",
                "includeBorderTitle": "--include-border-title",
                "sketchPadsOnFabLayers": "--sketch-pads-on-fab-layers",
                "hideDnpFootprintsOnFabLayers": "--hide-DNP-footprints-on-fab-layers",
                "sketchDnpFootprintsOnFabLayers": "--sketch-DNP-footprints-on-fab-layers",
                "crossoutDnpFootprintsOnFabLayers": "--crossout-DNP-footprints-on-fab-layers",
                "noX2": "--no-x2",
                "noNetlist": "--no-netlist",
                "subtractSoldermask": "--subtract-soldermask",
                "disableApertureMacros": "--disable-aperture-macros",
                "useDrillFileOrigin": "--use-drill-file-origin",
                "noProtelExt": "--no-protel-ext",
                "boardPlotParams": "--board-plot-params",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            precision = params.get("precision")
            if precision is not None:
                cmd += ["--precision", str(precision)]

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }

            files = sorted(p.name for p in Path(output_dir).iterdir() if p.is_file())
            return {"success": True, "outputDir": output_dir, "files": files}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting Gerbers: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_drill(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Generate drill files via kicad-cli (`pcb export drill`).

        Exposes the full Excellon/Gerber drill option set. Reads the saved
        .kicad_pcb on disk.
        """
        import subprocess

        logger.info("Exporting drill files via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_dir = params.get("outputDir")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_dir:
                return {"success": False, "message": "outputDir is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_dir = str(Path(output_dir).expanduser().resolve())
            # kicad-cli drill requires the output dir path to end with a separator
            Path(output_dir).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "drill", "--output", output_dir + os.sep]

            # Valued options (omit to use kicad-cli defaults)
            value_map = {
                "format": "--format",
                "drillOrigin": "--drill-origin",
                "excellonZerosFormat": "--excellon-zeros-format",
                "excellonOvalFormat": "--excellon-oval-format",
                "excellonUnits": "--excellon-units",
                "mapFormat": "--map-format",
                "gerberPrecision": "--gerber-precision",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None:
                    cmd += [flag, str(val)]

            # Boolean flags
            flag_map = {
                "excellonMirrorY": "--excellon-mirror-y",
                "excellonMinHeader": "--excellon-min-header",
                "excellonSeparateTh": "--excellon-separate-th",
                "generateMap": "--generate-map",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }

            files = sorted(p.name for p in Path(output_dir).iterdir() if p.is_file())
            return {"success": True, "outputDir": output_dir, "files": files}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 120 seconds"}
        except Exception as e:
            logger.error(f"Error exporting drill files: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_ipc2581(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export the PCB in IPC-2581 format via kicad-cli (`pcb export ipc2581`).

        IPC-2581 is a single-file MES/CAD interchange format carrying placement,
        nets, and BOM part data inline. The bom-col-* params map schematic fields
        to the BOM columns embedded in the file. Reads the saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting IPC-2581 via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "ipc2581", "--output", output_path]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "precision": "--precision",
                "version": "--version",
                "units": "--units",
                "bomColIntId": "--bom-col-int-id",
                "bomColMfgPn": "--bom-col-mfg-pn",
                "bomColMfg": "--bom-col-mfg",
                "bomColDistPn": "--bom-col-dist-pn",
                "bomColDist": "--bom-col-dist",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            if params.get("compress"):
                cmd.append("--compress")

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting IPC-2581: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_odb(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export the PCB in ODB++ format via kicad-cli (`pcb export odb`).

        ODB++ is a fab/assembly job archive. ``compression`` selects the output
        container (zip / tgz / none). Reads the saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting ODB++ via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "odb", "--output", output_path]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]
            for key, flag in {
                "precision": "--precision",
                "compression": "--compression",
                "units": "--units",
            }.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting ODB++: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_ipcd356(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Generate an IPC-D-356 netlist file via kicad-cli (`pcb export ipcd356`).

        IPC-D-356 is a bare-board electrical-test netlist consumed by flying-probe
        and bed-of-nails testers. Minimal option set (output + input only). Reads
        the saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting IPC-D-356 netlist via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "ipcd356", "--output", output_path]
            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting IPC-D-356: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_gencad(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export the PCB in GenCAD format via kicad-cli (`pcb export gencad`).

        GenCAD is an assembly/test interchange format. Exposes the padstack-flip,
        unique-pin/footprint, drill-origin, and store-origin flags. Reads the
        saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting GenCAD via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "gencad", "--output", output_path]

            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            flag_map = {
                "flipBottomPads": "--flip-bottom-pads",
                "uniquePins": "--unique-pins",
                "uniqueFootprints": "--unique-footprints",
                "useDrillOrigin": "--use-drill-origin",
                "storeOriginCoord": "--store-origin-coord",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting GenCAD: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_pos(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Generate a component placement (position) file via kicad-cli
        (`pcb export pos`).

        This is the rich CLI sibling of export_position_file: full option set
        (side, format, units, bottom-negate-X, drill origin, SMD-only, TH/DNP
        exclusion, gerber board edge). Reads the saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting position file via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "pos", "--output", output_path]

            value_map = {
                "side": "--side",
                "format": "--format",
                "units": "--units",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "bottomNegateX": "--bottom-negate-x",
                "useDrillFileOrigin": "--use-drill-file-origin",
                "smdOnly": "--smd-only",
                "excludeFpTh": "--exclude-fp-th",
                "excludeDnp": "--exclude-dnp",
                "gerberBoardEdge": "--gerber-board-edge",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting position file: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_pcb_pdf(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Plot the PCB to PDF via kicad-cli (`pcb export pdf`).

        Exposes the full layer-plot option set: layer lists, mirror, refdes/value
        exclusion, border+title, soldermask subtraction, DNP fab-layer modes,
        negative/B&W, theme, drill-shape, and the single/separate/multipage
        output modes. Reads the saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting PCB PDF via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "pdf", "--output", output_path]

            # kicad-cli plot commands need at least one layer ("At least one
            # layer must be specified"). Same default as get_board_2d_view.
            layers = params.get("layers") or ["F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "Edge.Cuts"]
            if layers:
                cmd += ["--layers", ",".join(layers) if isinstance(layers, list) else str(layers)]
            common_layers = params.get("commonLayers")
            if common_layers:
                cmd += [
                    "--common-layers",
                    (
                        ",".join(common_layers)
                        if isinstance(common_layers, list)
                        else str(common_layers)
                    ),
                ]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "theme": "--theme",
                "drillShapeOpt": "--drill-shape-opt",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "mirror": "--mirror",
                "excludeRefdes": "--exclude-refdes",
                "excludeValue": "--exclude-value",
                "includeBorderTitle": "--include-border-title",
                "subtractSoldermask": "--subtract-soldermask",
                "sketchPadsOnFabLayers": "--sketch-pads-on-fab-layers",
                "hideDnpFootprintsOnFabLayers": "--hide-DNP-footprints-on-fab-layers",
                "sketchDnpFootprintsOnFabLayers": "--sketch-DNP-footprints-on-fab-layers",
                "crossoutDnpFootprintsOnFabLayers": "--crossout-DNP-footprints-on-fab-layers",
                "negative": "--negative",
                "blackAndWhite": "--black-and-white",
                "modeSingle": "--mode-single",
                "modeSeparate": "--mode-separate",
                "modeMultipage": "--mode-multipage",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting PCB PDF: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_pcb_svg(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Plot the PCB to SVG via kicad-cli (`pcb export svg`).

        Exposes the full layer-plot option set: layer lists, mirror, soldermask
        subtraction, negative/B&W, theme, DNP fab-layer modes, page-size mode,
        fit-page, drill-shape, and single/multi output modes. Reads the saved
        .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting PCB SVG via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "svg", "--output", output_path]

            # kicad-cli plot commands need at least one layer ("At least one
            # layer must be specified"). Same default as get_board_2d_view.
            layers = params.get("layers") or ["F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "Edge.Cuts"]
            if layers:
                cmd += ["--layers", ",".join(layers) if isinstance(layers, list) else str(layers)]
            common_layers = params.get("commonLayers")
            if common_layers:
                cmd += [
                    "--common-layers",
                    (
                        ",".join(common_layers)
                        if isinstance(common_layers, list)
                        else str(common_layers)
                    ),
                ]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "theme": "--theme",
                "pageSizeMode": "--page-size-mode",
                "drillShapeOpt": "--drill-shape-opt",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "subtractSoldermask": "--subtract-soldermask",
                "mirror": "--mirror",
                "negative": "--negative",
                "blackAndWhite": "--black-and-white",
                "sketchPadsOnFabLayers": "--sketch-pads-on-fab-layers",
                "hideDnpFootprintsOnFabLayers": "--hide-DNP-footprints-on-fab-layers",
                "sketchDnpFootprintsOnFabLayers": "--sketch-DNP-footprints-on-fab-layers",
                "crossoutDnpFootprintsOnFabLayers": "--crossout-DNP-footprints-on-fab-layers",
                "fitPageToBoard": "--fit-page-to-board",
                "excludeDrawingSheet": "--exclude-drawing-sheet",
                "modeSingle": "--mode-single",
                "modeMulti": "--mode-multi",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting PCB SVG: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_pcb_dxf(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Plot the PCB to DXF via kicad-cli (`pcb export dxf`).

        Exposes the full layer-plot option set: layer lists, refdes/value
        exclusion, soldermask subtraction, contours, drill origin, border+title,
        output units, DNP fab-layer modes, drill-shape, and single/multi output
        modes. Reads the saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting PCB DXF via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "dxf", "--output", output_path]

            # kicad-cli plot commands need at least one layer ("At least one
            # layer must be specified"). Same default as get_board_2d_view.
            layers = params.get("layers") or ["F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "Edge.Cuts"]
            if layers:
                cmd += ["--layers", ",".join(layers) if isinstance(layers, list) else str(layers)]
            common_layers = params.get("commonLayers")
            if common_layers:
                cmd += [
                    "--common-layers",
                    (
                        ",".join(common_layers)
                        if isinstance(common_layers, list)
                        else str(common_layers)
                    ),
                ]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "outputUnits": "--output-units",
                "drillShapeOpt": "--drill-shape-opt",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "excludeRefdes": "--exclude-refdes",
                "excludeValue": "--exclude-value",
                "sketchPadsOnFabLayers": "--sketch-pads-on-fab-layers",
                "hideDnpFootprintsOnFabLayers": "--hide-DNP-footprints-on-fab-layers",
                "sketchDnpFootprintsOnFabLayers": "--sketch-DNP-footprints-on-fab-layers",
                "crossoutDnpFootprintsOnFabLayers": "--crossout-DNP-footprints-on-fab-layers",
                "subtractSoldermask": "--subtract-soldermask",
                "useContours": "--use-contours",
                "useDrillOrigin": "--use-drill-origin",
                "includeBorderTitle": "--include-border-title",
                "modeSingle": "--mode-single",
                "modeMulti": "--mode-multi",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting PCB DXF: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_gerber_single(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Plot the given layers to a single Gerber file via kicad-cli
        (`pcb export gerber`).

        Singular sibling of export_gerbers: emits ONE Gerber file containing the
        selected layers. Exposes the full single-file Plot option set (X2,
        netlist attributes, DNP fab-layer modes, soldermask subtraction, aperture
        macros, drill-file origin, precision, Protel extension). Reads the saved
        .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting single Gerber via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", "gerber", "--output", output_path]

            layers = params.get("layers")
            if not layers:
                return {
                    "success": False,
                    "message": "layers is required: export_gerber_single plots the listed "
                    "layer(s) into one Gerber file, e.g. ['F.Cu'] (use export_gerbers for a "
                    "full set)",
                }
            if layers:
                cmd += ["--layers", ",".join(layers) if isinstance(layers, list) else str(layers)]
            common_layers = params.get("commonLayers")
            if common_layers:
                cmd += [
                    "--common-layers",
                    (
                        ",".join(common_layers)
                        if isinstance(common_layers, list)
                        else str(common_layers)
                    ),
                ]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            flag_map = {
                "excludeRefdes": "--exclude-refdes",
                "excludeValue": "--exclude-value",
                "includeBorderTitle": "--include-border-title",
                "sketchPadsOnFabLayers": "--sketch-pads-on-fab-layers",
                "hideDnpFootprintsOnFabLayers": "--hide-DNP-footprints-on-fab-layers",
                "sketchDnpFootprintsOnFabLayers": "--sketch-DNP-footprints-on-fab-layers",
                "crossoutDnpFootprintsOnFabLayers": "--crossout-DNP-footprints-on-fab-layers",
                "noX2": "--no-x2",
                "noNetlist": "--no-netlist",
                "subtractSoldermask": "--subtract-soldermask",
                "disableApertureMacros": "--disable-aperture-macros",
                "useDrillFileOrigin": "--use-drill-file-origin",
                "noProtelExt": "--no-protel-ext",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            precision = params.get("precision")
            if precision is not None:
                cmd += ["--precision", str(precision)]

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            out_text = (result.stderr or result.stdout or "").strip()
            if result.returncode != 0 and "did you mean 'gerbers'" in out_text:
                # KiCad 10 dropped `pcb export gerber` (one file); only
                # `gerbers` (one file per layer, into a directory) is left.
                # Plot the first layer with the rest as --common-layers so all
                # requested layers land in ONE file, then move it into place.
                return self._export_gerber_single_kicad10(cmd, output_path, board_path)
            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{out_text or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting single Gerber: {e}")
            return {"success": False, "message": str(e)}

    def _export_gerber_single_kicad10(
        self, cmd: List[str], output_path: str, board_path: str
    ) -> Dict[str, Any]:
        """export_gerber_single on KiCad 10+, built from the `gerber` command line."""
        import shutil
        import subprocess
        import tempfile

        args = list(cmd)
        i = args.index("gerber")
        args[i] = "gerbers"

        def _take(flag: str) -> List[str]:
            if flag in args:
                j = args.index(flag)
                val = args[j + 1]
                del args[j : j + 2]
                return [x for x in val.split(",") if x]
            return []

        layers = _take("--layers")
        common = _take("--common-layers")
        _take("--output")
        args.remove(board_path)
        if not layers:
            return {"success": False, "message": "layers is required"}
        tmp = tempfile.mkdtemp(prefix="gerber_single_")
        try:
            args += ["--output", tmp, "--layers", layers[0]]
            if layers[1:] or common:
                args += ["--common-layers", ",".join(layers[1:] + common)]
            args.append(board_path)
            logger.info(f"Running (KiCad 10 single-Gerber fallback): {' '.join(args)}")
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )
            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            produced = [
                f
                for f in os.listdir(tmp)
                if not f.endswith(".gbrjob") and os.path.isfile(os.path.join(tmp, f))
            ]
            if len(produced) != 1:
                return {
                    "success": False,
                    "message": f"expected one Gerber file, kicad-cli wrote {len(produced)}",
                    "files": produced,
                }
            os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
            shutil.move(os.path.join(tmp, produced[0]), output_path)
            return {
                "success": True,
                "outputPath": output_path,
                "layers": layers + common,
                "note": "KiCad 10 has no single-file `pcb export gerber`; plotted with "
                "`gerbers` (first layer + the rest as common layers)",
            }
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _handle_export_3d_cli(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export a 3D model of the PCB via kicad-cli (`pcb export <fmt>`).

        Rich CLI sibling of export_3d / export_vrml. The ``format`` param selects
        the subcommand (step, glb, stl, ply, brep, xao, vrml) and only flags valid
        for that subcommand are forwarded. STEP/glb/stl/ply/brep/xao share the
        geometry/include flag set; vrml uses units + models-dir instead. Reads the
        saved .kicad_pcb.
        """
        import subprocess

        logger.info("Exporting 3D model via kicad-cli")
        try:
            board_path = params.get("boardPath") or self._current_board_path()
            output_path = params.get("outputPath")
            fmt = params.get("format")

            if not board_path:
                return {
                    "success": False,
                    "message": "boardPath is required (no current board could be resolved)",
                }
            if not Path(board_path).exists():
                return {"success": False, "message": f"Board not found: {board_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}
            valid_formats = ("step", "glb", "stl", "ply", "brep", "xao", "vrml")
            if fmt not in valid_formats:
                return {
                    "success": False,
                    "message": f"format must be one of {valid_formats}",
                }

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "pcb", "export", fmt, "--output", output_path]

            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            # Flags common to ALL 3D subcommands
            common_flags = {
                "force": "--force",
                "noUnspecified": "--no-unspecified",
                "noDnp": "--no-dnp",
            }
            # Flags shared by step/glb/stl/ply/brep/xao (NOT vrml)
            mesh_flags = {
                "gridOrigin": "--grid-origin",
                "drillOrigin": "--drill-origin",
                "substModels": "--subst-models",
                "boardOnly": "--board-only",
                "cutViasInBody": "--cut-vias-in-body",
                "noBoardBody": "--no-board-body",
                "noComponents": "--no-components",
                "includeTracks": "--include-tracks",
                "includePads": "--include-pads",
                "includeZones": "--include-zones",
                "includeInnerCopper": "--include-inner-copper",
                "includeSilkscreen": "--include-silkscreen",
                "includeSoldermask": "--include-soldermask",
                "fuseShapes": "--fuse-shapes",
                "fillAllVias": "--fill-all-vias",
            }
            # STEP-only flag
            step_flags = {
                "noOptimizeStep": "--no-optimize-step",
            }

            flag_map = dict(common_flags)
            if fmt != "vrml":
                flag_map.update(mesh_flags)
            if fmt == "step":
                flag_map.update(step_flags)
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            # Valued flags common to all: user-origin
            if params.get("userOrigin") is not None and params.get("userOrigin") != "":
                cmd += ["--user-origin", str(params["userOrigin"])]
            # Component filter + net filter + min distance: mesh subcommands only
            if fmt != "vrml":
                if params.get("componentFilter") is not None and params["componentFilter"] != "":
                    cmd += ["--component-filter", str(params["componentFilter"])]
                if params.get("netFilter") is not None and params["netFilter"] != "":
                    cmd += ["--net-filter", str(params["netFilter"])]
                if params.get("minDistance") is not None and params["minDistance"] != "":
                    cmd += ["--min-distance", str(params["minDistance"])]
            # VRML-only valued flags
            if fmt == "vrml":
                if params.get("units") is not None and params["units"] != "":
                    cmd += ["--units", str(params["units"])]
                if params.get("modelsDir") is not None and params["modelsDir"] != "":
                    cmd += ["--models-dir", str(params["modelsDir"])]
                if params.get("modelsRelative"):
                    cmd.append("--models-relative")

            cmd.append(board_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=300,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 300 seconds"}
        except Exception as e:
            logger.error(f"Error exporting 3D model: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_sch_bom(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Generate a Bill of Materials from a schematic via kicad-cli
        (`sch export bom`).

        Exposes the full BOM option set: presets, field/label lists, grouping,
        sorting, filtering, DNP/excluded handling, and the field/string/ref
        delimiters. schematicPath is required (no current-schematic resolver).
        """
        import subprocess

        logger.info("Exporting schematic BOM via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_path = params.get("outputPath")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "sch", "export", "bom", "--output", output_path]

            value_map = {
                "preset": "--preset",
                "formatPreset": "--format-preset",
                "fields": "--fields",
                "labels": "--labels",
                "groupBy": "--group-by",
                "sortField": "--sort-field",
                "sortAsc": "--sort-asc",
                "filter": "--filter",
                "fieldDelimiter": "--field-delimiter",
                "stringDelimiter": "--string-delimiter",
                "refDelimiter": "--ref-delimiter",
                "refRangeDelimiter": "--ref-range-delimiter",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "excludeDnp": "--exclude-dnp",
                "includeExcludedFromBom": "--include-excluded-from-bom",
                "keepTabs": "--keep-tabs",
                "keepLineBreaks": "--keep-line-breaks",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(schematic_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting schematic BOM: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_sch_pdf(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export a schematic to PDF via kicad-cli (`sch export pdf`).

        Exposes the full option set: drawing-sheet override, theme, B&W,
        exclude-drawing-sheet, default-font, the PDF popup/link/metadata
        excludes, no-background-color, and page selection. schematicPath is
        required.
        """
        import subprocess

        logger.info("Exporting schematic PDF via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_path = params.get("outputPath")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "sch", "export", "pdf", "--output", output_path]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "theme": "--theme",
                "defaultFont": "--default-font",
                "pages": "--pages",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "blackAndWhite": "--black-and-white",
                "excludeDrawingSheet": "--exclude-drawing-sheet",
                "excludePdfPropertyPopups": "--exclude-pdf-property-popups",
                "excludePdfHierarchicalLinks": "--exclude-pdf-hierarchical-links",
                "excludePdfMetadata": "--exclude-pdf-metadata",
                "noBackgroundColor": "--no-background-color",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(schematic_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting schematic PDF: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_sch_svg(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export a schematic to SVG via kicad-cli (`sch export svg`).

        Output is a directory (one SVG per page). Exposes drawing-sheet override,
        theme, B&W, exclude-drawing-sheet, default-font, no-background-color, and
        page selection. schematicPath is required.
        """
        import subprocess

        logger.info("Exporting schematic SVG via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_dir = params.get("outputDir")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            if not output_dir:
                return {"success": False, "message": "outputDir is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_dir = str(Path(output_dir).expanduser().resolve())
            Path(output_dir).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "sch", "export", "svg", "--output", output_dir]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "theme": "--theme",
                "defaultFont": "--default-font",
                "pages": "--pages",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "blackAndWhite": "--black-and-white",
                "excludeDrawingSheet": "--exclude-drawing-sheet",
                "noBackgroundColor": "--no-background-color",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(schematic_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }

            files = sorted(p.name for p in Path(output_dir).iterdir() if p.is_file())
            return {"success": True, "outputDir": output_dir, "files": files}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting schematic SVG: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_sch_dxf(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export a schematic to DXF via kicad-cli (`sch export dxf`).

        Output is a directory (one DXF per page). Exposes drawing-sheet override,
        theme, B&W, exclude-drawing-sheet, default-font, and page selection.
        schematicPath is required.
        """
        import subprocess

        logger.info("Exporting schematic DXF via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_dir = params.get("outputDir")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            if not output_dir:
                return {"success": False, "message": "outputDir is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_dir = str(Path(output_dir).expanduser().resolve())
            Path(output_dir).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "sch", "export", "dxf", "--output", output_dir]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "theme": "--theme",
                "defaultFont": "--default-font",
                "pages": "--pages",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "blackAndWhite": "--black-and-white",
                "excludeDrawingSheet": "--exclude-drawing-sheet",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(schematic_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }

            files = sorted(p.name for p in Path(output_dir).iterdir() if p.is_file())
            return {"success": True, "outputDir": output_dir, "files": files}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting schematic DXF: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_sch_hpgl(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export a schematic to HPGL via kicad-cli (`sch export hpgl`).

        Output is a directory (one plot per page). Exposes drawing-sheet
        override, exclude-drawing-sheet, default-font, page selection, pen size,
        and the origin/scale mode. schematicPath is required.
        """
        import subprocess

        logger.info("Exporting schematic HPGL via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_dir = params.get("outputDir")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            if not output_dir:
                return {"success": False, "message": "outputDir is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_dir = str(Path(output_dir).expanduser().resolve())
            Path(output_dir).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "sch", "export", "hpgl", "--output", output_dir]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "defaultFont": "--default-font",
                "pages": "--pages",
                "penSize": "--pen-size",
                "origin": "--origin",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            if params.get("excludeDrawingSheet"):
                cmd.append("--exclude-drawing-sheet")

            cmd.append(schematic_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }

            files = sorted(p.name for p in Path(output_dir).iterdir() if p.is_file())
            return {"success": True, "outputDir": output_dir, "files": files}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting schematic HPGL: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_sch_ps(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export a schematic to PostScript via kicad-cli (`sch export ps`).

        Output is a directory (one PS per page). Exposes drawing-sheet override,
        theme, B&W, exclude-drawing-sheet, default-font, no-background-color, and
        page selection. schematicPath is required.
        """
        import subprocess

        logger.info("Exporting schematic PostScript via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_dir = params.get("outputDir")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            if not output_dir:
                return {"success": False, "message": "outputDir is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_dir = str(Path(output_dir).expanduser().resolve())
            Path(output_dir).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "sch", "export", "ps", "--output", output_dir]

            if params.get("drawingSheet"):
                cmd += ["--drawing-sheet", params["drawingSheet"]]
            for kv in params.get("defineVar", []) or []:
                cmd += ["--define-var", kv]

            value_map = {
                "theme": "--theme",
                "defaultFont": "--default-font",
                "pages": "--pages",
            }
            for key, flag in value_map.items():
                val = params.get(key)
                if val is not None and val != "":
                    cmd += [flag, str(val)]

            flag_map = {
                "blackAndWhite": "--black-and-white",
                "excludeDrawingSheet": "--exclude-drawing-sheet",
                "noBackgroundColor": "--no-background-color",
            }
            for key, flag in flag_map.items():
                if params.get(key):
                    cmd.append(flag)

            cmd.append(schematic_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }

            files = sorted(p.name for p in Path(output_dir).iterdir() if p.is_file())
            return {"success": True, "outputDir": output_dir, "files": files}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting schematic PostScript: {e}")
            return {"success": False, "message": str(e)}

    def _handle_export_sch_python_bom(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export the legacy Python-BOM XML from a schematic via kicad-cli
        (`sch export python-bom`).

        Emits the legacy intermediate XML netlist consumed by the schematic
        editor's Python BOM scripts. Minimal option set (output + input only).
        schematicPath is required.
        """
        import subprocess

        logger.info("Exporting schematic Python-BOM via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            output_path = params.get("outputPath")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            if not output_path:
                return {"success": False, "message": "outputPath is required"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            output_path = str(Path(output_path).expanduser().resolve())
            parent = Path(output_path).parent
            if parent:
                Path(parent).mkdir(parents=True, exist_ok=True)

            cmd = [kicad_cli, "sch", "export", "python-bom", "--output", output_path]
            cmd.append(schematic_path)

            logger.info(f"Running: {' '.join(cmd)}")
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )

            if result.returncode != 0:
                return {
                    "success": False,
                    "message": f"kicad-cli failed (exit {result.returncode}): "
                    f"{(result.stderr or result.stdout or '').strip() or '(no output)'}",
                }
            return {"success": True, "outputPath": output_path}

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 180 seconds"}
        except Exception as e:
            logger.error(f"Error exporting schematic Python-BOM: {e}")
            return {"success": False, "message": str(e)}

    def _handle_generate_netlist(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Generate netlist from schematic and return structured JSON.

        Uses kicad-cli to export KiCad XML netlist to a temp file, then
        parses it into {components, nets} structure expected by the TS handler.
        """
        import subprocess
        import tempfile
        import xml.etree.ElementTree as ET

        logger.info("Generating netlist from schematic via kicad-cli")
        try:
            schematic_path = params.get("schematicPath")
            if not schematic_path:
                return {"success": False, "message": "Schematic path is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}

            kicad_cli = self._find_kicad_cli_static()
            if not kicad_cli:
                return {"success": False, "message": kicad_cli_not_found_message()}

            with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
                tmp_path = tmp.name

            try:
                cmd = [
                    kicad_cli,
                    "sch",
                    "export",
                    "netlist",
                    "--format",
                    "kicadxml",
                    "--output",
                    tmp_path,
                    schematic_path,
                ]
                logger.info(f"Running: {' '.join(cmd)}")
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )

                if result.returncode != 0:
                    return {
                        "success": False,
                        "message": f"kicad-cli failed (exit {result.returncode}): {result.stderr.strip()}",
                    }

                tree = ET.parse(tmp_path)
                root = tree.getroot()

                components = []
                for comp in root.findall("./components/comp"):
                    ref = comp.get("ref", "")
                    value = comp.findtext("value", "")
                    footprint = comp.findtext("footprint", "")
                    components.append({"reference": ref, "value": value, "footprint": footprint})

                nets = []
                for net in root.findall("./nets/net"):
                    net_name = net.get("name", "")
                    connections = []
                    for node in net.findall("node"):
                        connections.append(
                            {
                                "component": node.get("ref", ""),
                                "pin": node.get("pin", ""),
                            }
                        )
                    nets.append({"name": net_name, "connections": connections})

                logger.info(f"Generated netlist: {len(components)} components, {len(nets)} nets")
                return {"success": True, "netlist": {"components": components, "nets": nets}}

            finally:
                try:
                    Path(tmp_path).unlink()
                except OSError:
                    pass

        except FileNotFoundError:
            return {"success": False, "message": kicad_cli_not_found_message()}
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "kicad-cli timed out after 60 seconds"}
        except Exception as e:
            logger.error(f"Error generating netlist: {e}")
            return {"success": False, "message": str(e)}

    # ===================================================================
    # Schematic analysis tools (read-only)
    # ===================================================================

    def _handle_check_schematic_legibility(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Report what a reader would trip over on one sheet (see schematic_legibility)."""
        try:
            from pathlib import Path

            from commands.schematic_legibility import check_legibility

            schematic_path = params.get("schematicPath")
            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not Path(schematic_path).exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}
            result = check_legibility(Path(schematic_path), int(params.get("maxProblems", 200)))
            return {
                "success": True,
                **result,
                "message": f"{result['total']} legibility problem(s)",
            }
        except Exception as e:
            logger.error(f"Error checking schematic legibility: {e}")
            return {"success": False, "message": str(e)}

    def _handle_find_overlapping_elements(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Detect spatially overlapping symbols, wires, and labels"""
        logger.info("Finding overlapping elements in schematic")
        try:
            from pathlib import Path

            from commands.schematic_analysis import find_overlapping_elements

            schematic_path = params.get("schematicPath")
            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}

            tolerance = float(params.get("tolerance", 0.5))
            result = find_overlapping_elements(Path(schematic_path), tolerance)
            return {
                "success": True,
                **result,
                "message": f"Found {result['totalOverlaps']} overlap(s)",
            }
        except Exception as e:
            logger.error(f"Error finding overlapping elements: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    def _handle_get_elements_in_region(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List all wires, labels, and symbols within a rectangular region"""
        logger.info("Getting elements in schematic region")
        try:
            from pathlib import Path

            from commands.schematic_analysis import get_elements_in_region

            schematic_path = params.get("schematicPath")
            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}

            x1 = float(params.get("x1", 0))
            y1 = float(params.get("y1", 0))
            x2 = float(params.get("x2", 0))
            y2 = float(params.get("y2", 0))

            result = get_elements_in_region(Path(schematic_path), x1, y1, x2, y2)
            return {
                "success": True,
                **result,
                "message": f"Found {result['counts']['symbols']} symbols, {result['counts']['wires']} wires, {result['counts']['labels']} labels in region",
            }
        except Exception as e:
            logger.error(f"Error getting elements in region: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    def _handle_import_svg_logo(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Import an SVG file as PCB graphic polygons on the silkscreen"""
        logger.info("Importing SVG logo into PCB")
        try:
            from commands.svg_import import import_svg_to_pcb

            pcb_path = params.get("pcbPath")
            svg_path = params.get("svgPath")
            x = float(params.get("x", 0))
            y = float(params.get("y", 0))
            width = float(params.get("width", 10))
            layer = params.get("layer", "F.SilkS")
            stroke_width = float(params.get("strokeWidth", 0))
            filled = bool(params.get("filled", True))

            if not pcb_path or not svg_path:
                return {
                    "success": False,
                    "message": "Missing required parameters: pcbPath, svgPath",
                }

            result = import_svg_to_pcb(pcb_path, svg_path, x, y, width, layer, stroke_width, filled)

            # import_svg_to_pcb writes gr_poly entries directly to the .kicad_pcb file,
            # bypassing the pcbnew in-memory board object.  Any subsequent board.Save()
            # call would overwrite the file with the stale in-memory state, erasing the
            # logo.  Reload the board from disk so pcbnew's memory matches the file.
            if result.get("success") and self.board:
                reloaded = self._safe_load_board(pcb_path)
                if reloaded is not None:
                    self.board = reloaded
                    self._update_command_handlers()
                    logger.info("Reloaded board into pcbnew after SVG logo import")
                else:
                    logger.warning(
                        "Board reload after SVG import failed (non-fatal); "
                        "next mutation may operate on stale in-memory state"
                    )

            return result

        except Exception as e:
            logger.error(f"Error importing SVG logo: {str(e)}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    def _handle_snapshot_project(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Copy the entire project folder to a snapshot directory for checkpoint/resume."""
        import shutil
        from datetime import datetime
        from pathlib import Path

        try:
            step = params.get("step", "")
            label = params.get("label", "")
            prompt_text = params.get("prompt", "")
            # Determine project directory from loaded board or explicit path
            project_dir = None
            if self.board:
                board_file = self.board.GetFileName()
                if board_file:
                    project_dir = str(Path(board_file).parent)
            if not project_dir:
                project_dir = params.get("projectPath")
            if not project_dir or not Path(project_dir).is_dir():
                return {
                    "success": False,
                    "message": "Could not determine project directory for snapshot",
                }

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")

            # Save prompt + log into logs/ subdirectory before snapshotting
            logs_dir = Path(project_dir) / "logs"
            logs_dir.mkdir(exist_ok=True)

            prompt_file = None
            if prompt_text:
                prompt_filename = f"PROMPT_step{step}_{ts}.md" if step else f"PROMPT_{ts}.md"
                prompt_file = logs_dir / prompt_filename
                prompt_file.write_bytes(prompt_text.encode("utf-8"))
                logger.info(f"Prompt saved: {prompt_file}")

            # Copy current MCP session log into logs/ before snapshotting
            import platform

            system = platform.system()
            if system == "Windows":
                mcp_log_dir = Path(os.environ.get("APPDATA", "")) / "Claude" / "logs"
            elif system == "Darwin":
                mcp_log_dir = Path("~/Library/Logs/Claude").expanduser()
            else:
                mcp_log_dir = Path("~/.config/Claude/logs").expanduser()
            mcp_log_src = mcp_log_dir / "mcp-server-kicad.log"
            mcp_log_dest = None
            if mcp_log_src.exists():
                with open(mcp_log_src, "r", encoding="utf-8", errors="replace") as f:
                    all_lines = f.readlines()
                session_start = 0
                for i, line in enumerate(all_lines):
                    if "Initializing server" in line:
                        session_start = i
                session_lines = all_lines[session_start:]
                log_filename = f"mcp_log_step{step}_{ts}.txt" if step else f"mcp_log_{ts}.txt"
                mcp_log_dest = logs_dir / log_filename
                with open(mcp_log_dest, "w", encoding="utf-8", newline="") as f:
                    f.writelines(session_lines)
                logger.info(f"MCP session log saved: {mcp_log_dest} ({len(session_lines)} lines)")

            base_name = Path(project_dir).name
            suffix_parts = [p for p in [f"step{step}" if step else "", label, ts] if p]
            snapshot_name = base_name + "_snapshot_" + "_".join(suffix_parts)
            snapshots_base = Path(project_dir) / "snapshots"
            snapshots_base.mkdir(exist_ok=True)
            snapshot_dir = str(snapshots_base / snapshot_name)

            shutil.copytree(project_dir, snapshot_dir, ignore=shutil.ignore_patterns("snapshots"))
            logger.info(f"Project snapshot saved: {snapshot_dir}")
            return {
                "success": True,
                "message": f"Snapshot saved: {snapshot_name}",
                "snapshotPath": snapshot_dir,
                "sourceDir": project_dir,
                "promptSaved": str(prompt_file) if prompt_file else None,
                "mcpLogSaved": str(mcp_log_dest) if mcp_log_dest else None,
            }
        except Exception as e:
            logger.error(f"snapshot_project error: {e}")
            return {"success": False, "message": str(e)}

    def _handle_check_kicad_ui(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Check if KiCAD UI is running.

        `processes` is the single source of truth — `running` is derived from
        its length so the two fields cannot disagree. Previously they came
        from separate detection methods (pgrep regex vs. ps-aux substring) and
        could race or use different filters, producing the confusing
        `running=True, processes=[]` state users hit after quitting KiCAD.
        """
        logger.info("Checking if KiCAD UI is running")
        try:
            manager = KiCADProcessManager()
            # `processes` is the single source of truth (from #173) so
            # `running` can't disagree with it; and if KiCAD is up, opportunistically
            # (re)connect the IPC backend (#140) so a session that started before
            # KiCAD launched can fall up from SWIG to IPC.
            processes = manager.get_process_info()
            is_running = len(processes) > 0
            if is_running:
                self._try_enable_ipc_backend()

            return {
                "success": True,
                "running": is_running,
                "processes": processes,
                "message": "KiCAD is running" if is_running else "KiCAD is not running",
                **self._backend_status(),
            }
        except Exception as e:
            logger.error(f"Error checking KiCAD UI status: {str(e)}")
            return {"success": False, "message": str(e)}

    def _handle_launch_kicad_ui(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Launch KiCAD UI"""
        logger.info("Launching KiCAD UI")
        try:
            project_path = params.get("projectPath")
            auto_launch = params.get("autoLaunch", AUTO_LAUNCH_KICAD)

            # Convert project path to Path object if provided
            from pathlib import Path

            path_obj = Path(project_path) if project_path else None

            result = check_and_launch_kicad(path_obj, auto_launch)
            if result.get("running"):
                self._try_enable_ipc_backend(force=True)

            return {"success": True, **result, **self._backend_status()}
        except Exception as e:
            logger.error(f"Error launching KiCAD UI: {str(e)}")
            return {"success": False, "message": str(e)}

    def _handle_refill_zones(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Refill all copper pour zones on the board.

        pcbnew.ZONE_FILLER.Fill() can cause a C++ access violation (0xC0000005)
        that crashes the entire Python process when called from SWIG outside KiCAD UI.
        To avoid killing the main process we run the fill in an isolated subprocess.
        If the subprocess crashes or times out, we return a non-fatal warning so the
        caller can continue — KiCAD Pcbnew will refill zones automatically when the
        board is opened (press B).
        """
        logger.info("Refilling zones (subprocess isolation)")
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            # First save the board so the subprocess can load it fresh
            board_path = self.board.GetFileName()
            if not board_path:
                return {
                    "success": False,
                    "message": "Board has no file path — save first",
                }
            with preserve_project_settings(board_path):
                self.board.Save(board_path)

            zone_count = self.board.GetAreaCount() if hasattr(self.board, "GetAreaCount") else 0

            # Run pcbnew zone fill in an isolated subprocess to prevent crashes
            import subprocess
            import sys
            import textwrap

            script = textwrap.dedent(f"""
import pcbnew, sys
board = pcbnew.LoadBoard({repr(board_path)})
filler = pcbnew.ZONE_FILLER(board)
filler.Fill(board.Zones())
board.Save({repr(board_path)})
print("ok")
""")
            try:
                result = subprocess.run(
                    [sys.executable, "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )
                if result.returncode == 0 and "ok" in result.stdout:
                    # Reload board after subprocess modified it
                    reloaded = self._safe_load_board(board_path)
                    if reloaded is None:
                        return {
                            "success": False,
                            "message": (
                                "Zone fill subprocess succeeded but the board "
                                "could not be reloaded into pcbnew (SWIG state "
                                "is corrupt — restart the MCP server)"
                            ),
                            "zoneCount": zone_count,
                        }
                    self.board = reloaded
                    self._update_command_handlers()
                    # The subprocess wrote the filled board to this file. Record
                    # it, or the auto-save that follows takes that write for an
                    # external change and refuses.
                    self._record_board_signature()
                    logger.info("Zone fill subprocess succeeded")
                    return {
                        "success": True,
                        "message": f"Zones refilled successfully ({zone_count} zones)",
                        "zoneCount": zone_count,
                    }
                else:
                    logger.warning(
                        f"Zone fill subprocess failed: rc={result.returncode} stderr={result.stderr[:200]}"
                    )
                    return {
                        "success": False,
                        "message": "Zone fill failed in subprocess — zones are defined and will fill when opened in KiCAD (press B). Continuing is safe.",
                        "zoneCount": zone_count,
                        "details": (result.stderr[:300] if result.stderr else result.stdout[:300]),
                    }
            except subprocess.TimeoutExpired:
                logger.warning("Zone fill subprocess timed out after 60s")
                return {
                    "success": False,
                    "message": "Zone fill timed out — zones are defined and will fill when opened in KiCAD (press B). Continuing is safe.",
                    "zoneCount": zone_count,
                }

        except Exception as e:
            logger.error(f"Error refilling zones: {str(e)}")
            return {"success": False, "message": str(e)}

    # =========================================================================
    # IPC Backend handlers - these provide real-time UI synchronization
    # These methods are called automatically when IPC is available
    # =========================================================================

    def _ipc_route_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for route_trace - adds track with real-time UI update"""
        try:
            from kicad_api.ipc_backend import InvalidLayerError
            from utils.trace import LENGTH_UNITS_MM, length_unit_error, trace_waypoints

            layer = params.get("layer", "F.Cu")
            width = params.get("width", 0.25)
            net = params.get("net") or params.get("netName")

            if "points" in params:
                points = trace_waypoints(params)
                (start_x, start_y), (end_x, end_y) = points[0], points[-1]
                success = self.ipc_board_api.add_track_path(points, width, layer, net)
            else:
                # Each point is {x, y, unit}, as on the SWIG path (_get_point). The
                # older flat form (startX, startY, endX, endY) uses the top-level unit.
                # A missing coordinate used to become 0 and the trace was still drawn.
                points_mm = {}
                for name in ("start", "end"):
                    point = params.get(name)
                    if not isinstance(point, dict):
                        point = {
                            "x": params.get(f"{name}X"),
                            "y": params.get(f"{name}Y"),
                            "unit": params.get("unit", "mm"),
                        }
                    if point.get("x") is None or point.get("y") is None:
                        return {
                            "success": False,
                            "message": "Missing parameters",
                            "errorDetails": "start and end points (x, y) are required",
                        }
                    unit = point.get("unit") or "mm"
                    unit_error = length_unit_error(unit)
                    if unit_error:
                        unit_error["errorDetails"] += f" (in {name})"
                        return unit_error
                    points_mm[name] = (
                        point["x"] * LENGTH_UNITS_MM[unit],
                        point["y"] * LENGTH_UNITS_MM[unit],
                    )
                start_x, start_y = points_mm["start"]
                end_x, end_y = points_mm["end"]
                success = self.ipc_board_api.add_track(
                    start_x=start_x,
                    start_y=start_y,
                    end_x=end_x,
                    end_y=end_y,
                    width=width,
                    layer=layer,
                    net_name=net,
                )

            return {
                "success": success,
                "message": (
                    "Added trace (visible in KiCAD UI)" if success else "Failed to add trace"
                ),
                "trace": {
                    "start": {"x": start_x, "y": start_y, "unit": "mm"},
                    "end": {"x": end_x, "y": end_y, "unit": "mm"},
                    "layer": layer,
                    "width": width,
                    "net": net,
                },
            }
        except InvalidLayerError as e:
            return {"success": False, "message": "Invalid layer", "errorDetails": str(e)}
        except Exception as e:
            logger.error(f"IPC route_trace error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_route_differential_pair(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add both traces to the live board in one undo step."""
        from kicad_api.ipc_backend import InvalidLayerError

        positive = params.get("positiveNet") or params.get("netPos")
        negative = params.get("negativeNet") or params.get("netNeg")
        if not all(isinstance(n, str) and n.strip() for n in (positive, negative)):
            return {
                "success": False,
                "message": "Missing parameters",
                "errorDetails": "positiveNet and negativeNet are required",
            }
        try:
            pair = self.ipc_board_api.add_differential_pair(
                positive,
                negative,
                params.get("startPos"),
                params.get("endPos"),
                params.get("layer", "F.Cu"),
                params.get("width"),
                params.get("gap"),
            )
            result = {
                "success": True,
                "message": "Added differential pair traces",
                "diffPair": pair,
            }
            if "warnings" in pair:
                result["warnings"] = pair.pop("warnings")
            return result
        except InvalidLayerError as e:
            return {"success": False, "message": "Invalid layer", "errorDetails": str(e)}
        except Exception as e:
            logger.error("IPC differential pair failed: %s", e)
            return {
                "success": False,
                "message": "Failed to route differential pair",
                "errorDetails": str(e),
            }

    def _ipc_route_arc_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for route_arc_trace - adds copper arc with real-time UI update"""
        try:
            from kicad_api.ipc_backend import InvalidLayerError

            layer = params.get("layer", "F.Cu")
            width = params.get("width", 0.25)
            net = params.get("net")

            # Each point is {x, y, unit}, as on the SWIG path (_get_point).
            mm_per_unit = {"mm": 1.0, "mil": 0.0254, "inch": 25.4}
            points_mm = {}
            for name in ("start", "mid", "end"):
                point = params.get(name)
                if not isinstance(point, dict) or "x" not in point or "y" not in point:
                    return {
                        "success": False,
                        "message": "Missing parameters",
                        "errorDetails": "start, mid and end points (x, y) are required",
                    }
                unit = point.get("unit", "mm")
                if unit not in mm_per_unit:
                    return {
                        "success": False,
                        "message": "Invalid unit",
                        "errorDetails": f"Unknown unit {unit!r} in {name}; use mm, mil or inch",
                    }
                points_mm[name] = (
                    point["x"] * mm_per_unit[unit],
                    point["y"] * mm_per_unit[unit],
                )
            start_x, start_y = points_mm["start"]
            mid_x, mid_y = points_mm["mid"]
            end_x, end_y = points_mm["end"]

            # The backend checks the layer against the board, as for route_trace:
            # the board's own layer names work and missing inner layers do not.
            if not hasattr(self.ipc_board_api, "add_arc_track"):
                return {
                    "success": False,
                    "message": "IPC backend does not support arc track on this installation",
                }

            try:
                success = self.ipc_board_api.add_arc_track(
                    start_x=start_x,
                    start_y=start_y,
                    mid_x=mid_x,
                    mid_y=mid_y,
                    end_x=end_x,
                    end_y=end_y,
                    width=width,
                    layer=layer,
                    net_name=net,
                )
            except InvalidLayerError as e:
                return {"success": False, "message": "Invalid layer", "errorDetails": str(e)}

            return {
                "success": success,
                "message": (
                    "Added arc trace (visible in KiCAD UI)"
                    if success
                    else "Failed to add arc trace"
                ),
                "arc": {
                    "start": {"x": start_x, "y": start_y, "unit": "mm"},
                    "mid": {"x": mid_x, "y": mid_y, "unit": "mm"},
                    "end": {"x": end_x, "y": end_y, "unit": "mm"},
                    "layer": layer,
                    "width": width,
                    "net": net,
                },
            }
        except Exception as e:
            logger.error(f"IPC route_arc_trace error: {e}")
            return {"success": False, "message": str(e)}

    def _set_net_color(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """KiCad exposes class colors over IPC but no per-net color setter."""

        current = self._authoritative_board_path()
        path = params.get("boardPath", current)
        target = self._normalize_board_path(path)
        if not target or any(
            self._normalize_board_path(other) != target
            for other in (current, params.get("pcbPath"))
            if other is not None
        ):
            return {"success": False, "message": "Specify a boardPath matching the loaded board"}

        def check_target():
            if getattr(self, "session_backend", None) == "ipc":
                raise ValueError("Close the IPC project before editing net colors")
            if self.use_ipc and self._ipc_session_alive():
                live = self.ipc_backend.get_open_board_path()
                if not live or self._normalize_board_path(live) == target:
                    raise ValueError("Cannot confirm that the target PCB is closed")
            elif self.use_ipc and KiCADProcessManager.is_running():
                raise ValueError("KiCad is running but does not answer over IPC")

        result = set_color(
            params, path, loaded=self.board if current else None, check_target=check_target
        )
        result["_backend"] = "file"
        return result

    def _ipc_add_via(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for add_via - adds via with real-time UI update"""
        try:
            from commands.routing import via_request

            request, error = via_request(params)
            if error:
                return error
            size = request["diameter_mm"] or 0.8
            drill = request["drill_mm"] or 0.4
            net = request["net"]
            from_layer = params.get("from_layer", "F.Cu")
            to_layer = params.get("to_layer", "B.Cu")

            success = self.ipc_board_api.add_via(
                x=request["x_mm"],
                y=request["y_mm"],
                diameter=size,
                drill=drill,
                net_name=net,
                via_type="through",
            )

            return {
                "success": success,
                "message": ("Added via (visible in KiCAD UI)" if success else "Failed to add via"),
                "via": {
                    "position": {"x": request["x"], "y": request["y"], "unit": request["unit"]},
                    "size": size,
                    "drill": drill,
                    "from_layer": from_layer,
                    "to_layer": to_layer,
                    "net": net,
                },
            }
        except Exception as e:
            logger.error(f"IPC add_via error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_route_pad_to_pad(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for route_pad_to_pad - routes between live pad positions (#597).

        Same parameters and reply as the SWIG route_pad_to_pad; the tracks and
        via go through the IPC route_trace and add_via handlers.
        """
        try:
            from_ref = params.get("fromRef")
            from_pad = str(params.get("fromPad", ""))
            to_ref = params.get("toRef")
            to_pad = str(params.get("toPad", ""))
            layer = params.get("layer", "F.Cu")
            width = params.get("width")
            net = params.get("net")

            if not from_ref or not from_pad or not to_ref or not to_pad:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "fromRef, fromPad, toRef, toPad are all required",
                }

            components = {}
            for ref in (from_ref, to_ref):
                component = self.ipc_board_api.get_component_pads(ref)
                if component is None:
                    return {
                        "success": False,
                        "message": f"Component not found: {ref}",
                        "errorDetails": f"'{ref}' does not exist on the board",
                    }
                components[ref] = component

            def find_pad(ref: str, number: str) -> Optional[Dict[str, Any]]:
                return next((p for p in components[ref]["pads"] if p["number"] == number), None)

            start_pad = find_pad(from_ref, from_pad)
            end_pad = find_pad(to_ref, to_pad)
            if not start_pad:
                return {
                    "success": False,
                    "message": f"Pad not found: {from_ref} pad {from_pad}",
                    "errorDetails": f"Check pad number for {from_ref}",
                }
            if not end_pad:
                return {
                    "success": False,
                    "message": f"Pad not found: {to_ref} pad {to_pad}",
                    "errorDetails": f"Check pad number for {to_ref}",
                }

            sx, sy = start_pad["position"]["x"], start_pad["position"]["y"]
            ex, ey = end_pad["position"]["x"], end_pad["position"]["y"]
            if not net:
                net = start_pad["net"] or end_pad["net"] or ""

            # As in SWIG: the footprint's side decides the copper layer of its pads.
            start_layer = components[from_ref]["layer"]
            end_layer = components[to_ref]["layer"]
            copper_layers = {"F.Cu", "B.Cu"}
            needs_via = (
                start_layer in copper_layers
                and end_layer in copper_layers
                and start_layer != end_layer
            )

            def trace(x1: float, y1: float, x2: float, y2: float, on: str) -> Dict[str, Any]:
                request: Dict[str, Any] = {
                    "start": {"x": x1, "y": y1, "unit": "mm"},
                    "end": {"x": x2, "y": y2, "unit": "mm"},
                    "layer": on,
                    "net": net,
                }
                if width is not None:
                    request["width"] = width
                return self._ipc_route_trace(request)

            if needs_via:
                via_x, via_y = sx, (sy + ey) / 2
                steps = {
                    "track to via": trace(sx, sy, via_x, via_y, start_layer),
                    "via": self._ipc_add_via(
                        {
                            "position": {"x": via_x, "y": via_y, "unit": "mm"},
                            "net": net,
                            "from_layer": start_layer,
                            "to_layer": end_layer,
                        }
                    ),
                    "track from via": trace(via_x, via_y, ex, ey, end_layer),
                }
                failed = [name for name, step in steps.items() if not step.get("success")]
                route = f"{from_ref}.{from_pad} → via → {to_ref}.{to_pad}"
                result: Dict[str, Any] = {
                    "success": not failed,
                    "message": (
                        f"Routed {route} (net: {net}, via at {via_x:.2f},{via_y:.2f})"
                        if not failed
                        else f"Failed to route {route}"
                    ),
                    "via_added": bool(steps["via"].get("success")),
                    "via_position": {"x": via_x, "y": via_y},
                }
                if failed:
                    added = [name for name in steps if name not in failed]
                    result["errorDetails"] = f"Not added: {', '.join(failed)}" + (
                        f"; added: {', '.join(added)}" if added else ""
                    )
            else:
                result = trace(sx, sy, ex, ey, layer if layer else start_layer)

            if result.get("success"):
                result["fromPad"] = {"ref": from_ref, "pad": from_pad, "x": sx, "y": sy}
                result["toPad"] = {"ref": to_ref, "pad": to_pad, "x": ex, "y": ey}
            return result
        except Exception as e:
            logger.error(f"IPC route_pad_to_pad error: {e}")
            return {
                "success": False,
                "message": "Failed to route pad to pad",
                "errorDetails": str(e),
            }

    def _saved_design_rules(self, params: Dict[str, Any]) -> Dict[str, Any]:
        current = self._authoritative_board_path()
        # An explicit path selects a closed project, never a live fallback.
        from commands.set_rules import update_saved

        try:
            if current or self.board is not None or getattr(self, "session_backend", None) == "ipc":
                raise ValueError("Close the loaded project before selecting a saved board")
            path = Path(params["boardPath"])
            target = self._normalize_board_path(path)
            if "pcbPath" in params and self._normalize_board_path(params["pcbPath"]) != target:
                raise ValueError("Conflicting board paths")
            self._connect_ipc_if_kicad_started()

            def check_closed():
                if self.use_ipc:
                    if not self._ipc_session_alive():
                        raise ValueError("Cannot confirm that the target project is closed")
                    live = self.ipc_backend.get_open_board_path()
                    doc = self.ipc_board_api._kicad.get_board().document
                    active = Path(doc.project.path) / doc.board_filename
                    if (
                        not live
                        or not doc.project.name
                        or not active.is_absolute()
                        or self._normalize_board_path(active) != self._normalize_board_path(live)
                        or self._normalize_board_path(live) == target
                        or (Path(doc.project.path) / (doc.project.name + ".kicad_pro")).resolve()
                        == path.with_suffix(".kicad_pro").resolve()
                    ):
                        raise ValueError("Close the target project in KiCad first")
                elif KiCADProcessManager.is_running(assume_running_on_error=True):
                    raise ValueError("Cannot confirm that the target project is closed without IPC")

            return update_saved(path, params, check_closed)
        except Exception as exc:
            return dict(
                success=False, message="Cannot edit saved design rules", errorDetails=str(exc)
            )

    def _ipc_set_design_rules(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.set_rules import update_live

        try:
            api = self.ipc_board_api
            if not self._ipc_session_alive():
                raise ValueError("IPC is disconnected")
            board = api._kicad.get_board()
            doc = board.document
            path = Path(doc.project.path) / doc.board_filename
            if not path.is_absolute() or not doc.project.name or not doc.board_filename:
                raise ValueError("Open a named PCB project before updating defaults")
            target = self._normalize_board_path(path)
            current = self._authoritative_board_path()
            if current and self._normalize_board_path(current) != target:
                raise ValueError("Design rule target does not match the live PCB")

            def check_target():
                active = api._kicad.get_board().document
                if (
                    active.project.name != doc.project.name
                    or self._normalize_board_path(Path(active.project.path) / active.board_filename)
                    != target
                    or self._normalize_board_path(api.get_open_board_path()) != target
                ):
                    raise ValueError("Cannot confirm the active PCB project")

            return update_live(board, params, check_target)
        except Exception as exc:
            return dict(
                success=False, message="Cannot update live design rules", errorDetails=str(exc)
            )

    def _ipc_create_netclass(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.ipc_netclass import create_live_netclass

        try:
            api = self.ipc_board_api
            board = api._kicad.get_board()
            doc = board.document
            path = Path(doc.project.path) / doc.board_filename
            if not path.is_absolute() or not doc.project.name or not doc.board_filename:
                raise ValueError("Open a named PCB project before creating a net class")
            target = self._normalize_board_path(path)
            for requested in (
                self._authoritative_board_path(),
                params.get("boardPath"),
                params.get("pcbPath"),
            ):
                if requested and self._normalize_board_path(requested) != target:
                    raise ValueError("Net class target does not match the live PCB")

            def check_target():
                if self._normalize_board_path(api.get_open_board_path()) != target:
                    raise ValueError("Cannot confirm the active PCB project")

            check_target()
            return create_live_netclass(board, params, check_target)
        except Exception as exc:
            return {
                "success": False,
                "message": "Cannot create live net class",
                "errorDetails": str(exc),
            }

    def _ipc_add_net(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for add_net"""
        # Note: Net creation via IPC is limited - nets are typically created
        # when components are placed. Return success for compatibility.
        name = params.get("name")
        logger.info(f"IPC add_net: {name} (nets auto-created with components)")
        return {
            "success": True,
            "message": f"Net '{name}' will be created when components are connected",
            "net": {"name": name},
        }

    def _ipc_add_copper_pour(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for add_copper_pour - adds zone with real-time UI update.

        Mirrors the SWIG handler's checks: per-point units are converted to mm,
        an unknown net is an error, and padConnection is applied.
        """
        from commands.routing import LENGTH_UNITS_MM
        from kicad_api.ipc_backend import InvalidLayerError

        try:
            layer = params.get("layer", "F.Cu")
            net = params.get("net")
            clearance = params.get("clearance", 0.5)
            min_width = params.get("minWidth", 0.25)
            # The tool schema sends `outline`; `points` is the older key.
            points = params.get("outline") or params.get("points") or []
            priority = params.get("priority", 0)
            fill_type = params.get("fillType", "solid")
            name = params.get("name", "")
            pad_connection = params.get("padConnection")  # thermal | solid | none

            if pad_connection is not None and pad_connection not in ("thermal", "solid", "none"):
                return {
                    "success": False,
                    "message": "Invalid padConnection",
                    "errorDetails": "padConnection must be one of thermal, solid, none",
                }

            if not points or len(points) < 3:
                return {
                    "success": False,
                    "message": "At least 3 points are required for copper pour outline",
                }

            # Points may carry their own unit (add_zone sends mil/inch);
            # ipc_board_api.add_zone takes mm.
            formatted_points = []
            for point in points:
                unit = point.get("unit", "mm")
                if unit not in LENGTH_UNITS_MM:
                    return {
                        "success": False,
                        "message": "Invalid unit",
                        "errorDetails": (
                            f"point unit must be one of {sorted(LENGTH_UNITS_MM)}, got {unit!r}"
                        ),
                    }
                scale = LENGTH_UNITS_MM[unit]
                formatted_points.append(
                    {"x": point.get("x", 0) * scale, "y": point.get("y", 0) * scale}
                )

            # add_zone leaves the zone net-less when the name matches nothing.
            if net and net not in {n.get("name") for n in self.ipc_board_api.get_nets()}:
                return {
                    "success": False,
                    "message": "Unknown net",
                    "errorDetails": f"Net '{net}' does not exist on the board",
                }

            try:
                success = self.ipc_board_api.add_zone(
                    points=formatted_points,
                    layer=layer,
                    net_name=net,
                    clearance=clearance,
                    min_thickness=min_width,
                    priority=priority,
                    fill_mode=fill_type,
                    name=name,
                    pad_connection=pad_connection,
                )
            except InvalidLayerError as e:
                return {"success": False, "message": "Invalid layer", "errorDetails": str(e)}

            return {
                "success": success,
                "message": (
                    "Added copper pour (visible in KiCAD UI)"
                    if success
                    else "Failed to add copper pour"
                ),
                "pour": {
                    "layer": layer,
                    "net": net,
                    "clearance": clearance,
                    "minWidth": min_width,
                    "priority": priority,
                    "fillType": fill_type,
                    "padConnection": pad_connection or "thermal",
                    "pointCount": len(points),
                },
            }
        except Exception as e:
            logger.error(f"IPC add_copper_pour error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_add_copper_keepout(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Create a copper-fill keepout in the live PCB editor only."""
        try:
            return self.ipc_board_api.add_copper_keepout(
                board_path=params.get("boardPath"),
                name=params.get("name"),
                layers=params.get("layers"),
                points=params.get("points"),
            )
        except Exception as error:
            logger.error("IPC add_copper_keepout error: %s", error)
            return {"success": False, "message": str(error)}

    def _ipc_refill_zones(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for refill_zones - refills all zones with real-time UI update"""
        try:
            success = self.ipc_board_api.refill_zones()

            return {
                "success": success,
                "message": (
                    "Zones refilled (visible in KiCAD UI)" if success else "Failed to refill zones"
                ),
            }
        except Exception as e:
            logger.error(f"IPC refill_zones error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_add_text(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for add_text/add_board_text - adds text with real-time UI update"""
        try:
            text = params.get("text", "")
            position = requested_position(params)
            if not text or not position:
                # Without this the text went to (0, 0)
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "text and position (or x and y in mm) are required",
                }
            from utils.geometry import nm, point_nm, unit_scale

            scale = unit_scale(position["unit"])
            x, y = point_nm(position, scale)
            size = nm(params.get("size", 1.0), scale, positive=True)
            thickness = nm(params.get("thickness", 0.15), scale, positive=True)
            layer = params.get("layer", "F.SilkS")
            rotation = params.get("rotation", 0)
            style = params.get("style") or "normal"
            if style not in TEXT_STYLES:
                return {
                    "success": False,
                    "message": f"style must be one of {', '.join(TEXT_STYLES)}, got {style!r}",
                }

            success = self.ipc_board_api.add_text(
                text=text,
                x=x / 1_000_000,
                y=y / 1_000_000,
                layer=layer,
                size=size / 1_000_000,
                rotation=rotation,
                bold=style == "bold",
                italic=style == "italic",
                thickness=thickness / 1_000_000,
                mirror=params.get("mirror", False),
            )

            return {
                "success": success,
                "message": (
                    f"Added text '{text}' (visible in KiCAD UI)"
                    if success
                    else "Failed to add text"
                ),
            }
        except Exception as e:
            logger.error(f"IPC add_text error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_set_board_size(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for set_board_size"""
        try:
            width = params.get("width", 100)
            height = params.get("height", 100)
            unit = params.get("unit", "mm")

            success = self.ipc_board_api.set_size(width, height, unit)

            return {
                "success": success,
                "message": (
                    f"Board size set to {width}x{height} {unit} (visible in KiCAD UI)"
                    if success
                    else "Failed to set board size"
                ),
                "boardSize": {"width": width, "height": height, "unit": unit},
            }
        except Exception as e:
            logger.error(f"IPC set_board_size error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_get_board_extents(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError

        if self.ipc_board_api is None or not self._ipc_has_open_board():
            return {"success": False, "message": "No IPC board", "_no_open_document": True}
        try:
            return {
                "success": True,
                "extents": self.ipc_board_api.get_extents(params.get("unit", "mm")),
            }
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {"success": False, "message": f"Failed to get board extents: {exc}"}

    def _ipc_get_board_2d_view(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Render a copy of the unsaved board without changing the open document."""
        from commands.board.view import BoardViewCommands
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_snapshot import board_snapshot

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            if not path or self.ipc_board_api is None:
                return {"success": False, "message": "No IPC board", "_no_open_document": True}
            # The editor may have switched boards since dispatch, and _get_board can be cached.
            board = self.ipc_board_api._get_board()
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {"success": False, "message": f"Failed to access live board: {exc}"}
        try:
            doc = board.document
            document_path = os.path.join(doc.project.path, doc.board_filename)
            destination = params.get("pcbPath") or path
            target = self._normalize_board_path(destination)
            if (
                self._normalize_board_path(path) != target
                or self._normalize_board_path(document_path) != target
            ):
                return {
                    "success": False,
                    "message": "Live board does not match the preview target",
                    "_no_open_document": True,
                }
            with board_snapshot(board, include_project=True) as snapshot:
                return BoardViewCommands().get_board_2d_view(
                    {**params, "pcbPath": destination}, snapshot=str(snapshot)
                )
        except Exception as exc:
            return {"success": False, "message": f"Failed to render live board: {exc}"}

    def _ipc_get_board_info(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for get_board_info"""
        try:
            size = self.ipc_board_api.get_size()

            # A live KiCad with no open document returns a zeroed size carrying an
            # error string. That is a failure, not success — never report
            # success:true with zeroed counts + an embedded error (contract
            # violation). Signal _no_open_document so the dispatcher can fall back
            # to the SWIG/file backend.
            if isinstance(size, dict) and size.get("error"):
                if size.get("_geometry_error") and self._ipc_has_open_board():
                    return {
                        "success": False,
                        "message": f"Failed to read board size: {size['error']}",
                    }
                return {
                    "success": False,
                    "message": f"No board open in the live KiCad: {size['error']}",
                    "_no_open_document": True,
                }

            components = self.ipc_board_api.list_components()
            tracks = self.ipc_board_api.get_tracks()
            vias = self.ipc_board_api.get_vias()
            nets = self.ipc_board_api.get_nets()

            return {
                "success": True,
                "boardInfo": {
                    "size": size,
                    "componentCount": len(components),
                    "trackCount": len(tracks),
                    "viaCount": len(vias),
                    "netCount": len(nets),
                    "backend": "ipc",
                    "realtime": True,
                },
            }
        except Exception as e:
            logger.error(f"IPC get_board_info error: {e}")
            return {"success": False, "message": str(e), "_no_open_document": True}

    def _ipc_create_copies(self, params: Dict[str, Any], *, array: bool) -> Dict[str, Any]:
        from commands.ipc_component_copies import create_copies

        # Do not write through a cached Board after the user switches documents.
        try:
            board = self.ipc_board_api._kicad.get_board()
            doc = board.document
            target = Path(doc.project.path) / doc.board_filename
        except Exception as exc:
            return {"success": False, "message": "No live PCB", "errorDetails": str(exc)}
        pinned = getattr(self, "session_board_path", None)
        if pinned and self._normalize_board_path(target) != self._normalize_board_path(pinned):
            return {"success": False, "message": "The live PCB does not match the pinned board"}
        return create_copies(board, params, array=array)

    def _ipc_duplicate_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_create_copies(params, array=False)

    def _ipc_place_component_array(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_create_copies(params, array=True)

    def _ipc_place_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for place_component - places component with real-time UI update"""
        from commands.ipc_place import PlacementUncertain
        from utils.geometry import placement_position

        try:
            reference = params.get("reference") or ""
            footprint = params.get("footprint") or params.get("componentId") or ""
            position = placement_position(params)
            targets = [
                getattr(self, "session_board_path", None),
                params.get("boardPath"),
                params.get("pcbPath"),
            ]
            if any(targets):
                path = self._normalize_board_path(self.ipc_board_api._board_file_path())
                if not path or any(self._normalize_board_path(t) != path for t in targets if t):
                    raise ValueError("Placement target does not match the live PCB")
            if not footprint or position is None:
                return {
                    "success": False,
                    "message": "componentId (or footprint) and position (or x/y) are required",
                }
            x, y, unit = position["x"], position["y"], position["unit"]
            rotation = params.get("rotation", 0)
            layer = params.get("layer", "F.Cu")
            value = params.get("value", "")

            # Convert to mm since ipc_backend expects mm
            if unit == "inch":
                x = x * 25.4
                y = y * 25.4
            elif unit == "mil":
                x = x * 0.0254
                y = y * 0.0254

            from kicad_api.ipc_backend import InvalidLayerError

            try:
                success = self.ipc_board_api.place_component(
                    reference=reference,
                    footprint=footprint,
                    x=x,
                    y=y,
                    rotation=rotation,
                    layer=layer,
                    value=value,
                )
            except InvalidLayerError as e:
                return {"success": False, "message": "Invalid layer", "errorDetails": str(e)}

            return {
                "success": success,
                "message": (
                    f"Placed component {reference} (visible in KiCAD UI)"
                    if success
                    else "Failed to place component"
                ),
                "component": {
                    "reference": reference,
                    "footprint": footprint,
                    "position": {"x": x, "y": y, "unit": "mm"},
                    "rotation": rotation,
                    "layer": layer,
                },
            }
        except PlacementUncertain as exc:
            return {"success": False, "message": str(exc), "committed": exc.committed}
        except Exception as e:
            logger.error(f"IPC place_component error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_suggest_placement(self, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from kicad_api.placement import suggest_placement

            target = self._authoritative_board_path()
            if self.session_backend == "ipc" and not target:
                raise ValueError("Cannot identify the IPC session board")
            return suggest_placement(self.ipc_board_api, params, target)
        except Exception as exc:
            return {
                "success": False,
                "message": "IPC suggest_placement failed",
                "errorDetails": str(exc),
            }

    def _ipc_check_placement_clearance(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_geometry import component_geometry
        from utils.placement_clearance import placement_clearance

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            try:
                board = self.ipc_board_api._get_board()
            except IPCConnectionError as exc:
                return {"success": False, "message": str(exc), "_no_open_document": True}
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            geometry = component_geometry(board, {"refs": params.get("refs")})
            if not geometry.get("success"):
                return geometry
            rows = geometry["geometries"]
            result = placement_clearance(rows, params)
            result["courtyardApproximate"] = any(row.get("courtyardApproximate") for row in rows)
            return result
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to check placement clearance",
                "errorDetails": str(exc),
            }

    def _ipc_edit_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.ipc_edit_component import edit_live_fields

        return self._ipc_footprint_field_edit(params, edit_live_fields, "edit component")

    def _ipc_move_footprint_text(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.ipc_footprint_text import move_live_text

        return self._ipc_footprint_field_edit(params, move_live_text, "move footprint text")

    def _ipc_footprint_field_edit(self, params, handler, action):
        try:
            board = self.ipc_board_api._kicad.get_board()
            doc = board.document
            path = Path(doc.project.path) / doc.board_filename
            if not path.is_absolute() or not doc.board_filename:
                raise ValueError("Open a named PCB before editing footprint text")
            target = self._normalize_board_path(path)
            for requested in (
                self._authoritative_board_path(),
                params.get("boardPath"),
                params.get("pcbPath"),
            ):
                if requested and self._normalize_board_path(requested) != target:
                    raise ValueError("Footprint text target does not match the live PCB")

            def check_target():
                if not self._ipc_board_path_matches(path):
                    raise ValueError("Cannot confirm the active PCB")

            return handler(board, params, check_target)
        except Exception as exc:
            return {
                "success": False,
                "message": f"Failed to {action}",
                "errorDetails": str(exc),
            }

    def _ipc_group_components(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.ipc_group import group_live

        try:
            board = self.ipc_board_api._kicad.get_board()
            doc = board.document
            path = Path(doc.project.path) / doc.board_filename
            if not path.is_absolute() or not doc.board_filename:
                raise ValueError("Open a named PCB before grouping components")
            target = self._normalize_board_path(path)
            for requested in (
                self._authoritative_board_path(),
                params.get("boardPath"),
                params.get("pcbPath"),
            ):
                if requested and self._normalize_board_path(requested) != target:
                    raise ValueError("Group target does not match the live PCB")

            def check_target():
                if not self._ipc_board_path_matches(path):
                    raise ValueError("Cannot confirm the active PCB")

            return group_live(board, params, check_target)
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to group components",
                "errorDetails": str(exc),
            }

    def _ipc_align_components(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.alignment import align_live

        pinned = getattr(self, "session_board_path", None)
        if pinned and not self._ipc_board_path_matches(pinned):
            return {"success": False, "message": "The live PCB does not match the pinned board"}
        board = self._ipc_board_for_read()
        if board is None:
            return {"success": False, "message": "No live PCB; no alignment applied"}
        return align_live(board, params)

    def _ipc_move_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for move_component - moves component with real-time UI update"""
        try:
            reference = params.get("reference", params.get("componentId", ""))
            position = requested_position(params)
            if not position:
                # Without this the move went to (0, 0)
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "position (or x and y in mm) is required",
                }
            x, y, unit = position["x"], position["y"], position["unit"]
            rotation = params.get("rotation")

            # Convert to mm since ipc_backend.move_component expects mm
            if unit == "inch":
                x = x * 25.4
                y = y * 25.4
            elif unit == "mil":
                x = x * 0.0254
                y = y * 0.0254

            from kicad_api.ipc_backend import InvalidLayerError, IPCRequestError

            # The layer used to be ignored: no flip, and the reply still said success.
            try:
                success = self.ipc_board_api.move_component(
                    reference=reference, x=x, y=y, rotation=rotation, layer=params.get("layer")
                )
            except InvalidLayerError as e:
                return {"success": False, "message": "Invalid layer", "errorDetails": str(e)}
            except IPCRequestError as e:
                return {
                    "success": False,
                    "message": "Failed to move component",
                    "errorDetails": str(e),
                }

            return {
                "success": success,
                "message": (
                    f"Moved component {reference} (visible in KiCAD UI)"
                    if success
                    else "Failed to move component"
                ),
            }
        except Exception as e:
            logger.error(f"IPC move_component error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_delete_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for delete_component - deletes component with real-time UI update"""
        try:
            reference = params.get("reference", params.get("componentId", ""))

            success = self.ipc_board_api.delete_component(reference=reference)

            return {
                "success": success,
                "message": (
                    f"Deleted component {reference} (visible in KiCAD UI)"
                    if success
                    else "Failed to delete component"
                ),
            }
        except Exception as e:
            logger.error(f"IPC delete_component error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_find_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from kicad_api.ipc_backend import find_components

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            board = self.ipc_board_api._get_board()
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return find_components(board, params)
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to find components",
                "errorDetails": str(exc),
            }

    def _ipc_get_component_list(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Read anchors and optional pad centres from the same live footprints."""
        try:
            from utils.component_query import _pad_number_key, _query_box, row_inside_query

            raw_box = params.get("boundingBox")
            box = None
            if raw_box is not None:
                box, error = _query_box(raw_box)
                if error:
                    return {"success": False, "message": error, "errorDetails": error}
            layer = params.get("layer")
            if layer is not None and not isinstance(layer, str):
                return {
                    "success": False,
                    "message": "layer must be a string",
                    "errorDetails": "layer",
                }
            include_pads = bool(params.get("includePads"))
            match_pads = bool(params.get("matchPadCenter"))
            if include_pads or (match_pads and box is not None):
                components = self.ipc_board_api.list_components(include_pads=True)
            else:
                components = self.ipc_board_api.list_components()

            kept = []
            for comp in components:
                shown = self._normalize_ipc_layer_name(comp.get("layer", ""))
                row = dict(comp)
                row["layer"] = shown
                pads = row.pop("pads", [])
                if not row_inside_query(row, box, layer, match_pads, pads):
                    continue
                if include_pads:
                    row["pads"] = sorted(pads, key=lambda pad: _pad_number_key(pad["number"]))
                kept.append(row)

            return {"success": True, "components": kept, "count": len(kept)}
        except Exception as e:
            logger.error(f"IPC get_component_list error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_add_component_3d_model(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for add_component_3d_model — live edit of placed footprints."""
        try:
            references = params.get("reference", params.get("references"))
            if references is None:
                return {"success": False, "message": "reference (or references) is required"}
            return self.ipc_board_api.add_3d_model(
                references=references,
                model_path=params.get("modelPath", ""),
                offset=params.get("offset"),
                scale=params.get("scale"),
                rotate=params.get("rotate"),
                replace=params.get("replace", True),
            )
        except Exception as e:
            logger.error(f"IPC add_component_3d_model error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_save_project(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for save_project.

        ``BoardAPI.save()`` and ``BoardAPI.save_as(filename, overwrite=False)``
        are different operations: ``save_as`` targets a *new* file and refuses an
        existing destination unless ``overwrite`` is set. A caller that echoes
        the currently loaded path back as ``filename`` means "save", so collapse
        that to ``save()`` here as well as in the save_board wrapper — otherwise
        the same call succeeds on SWIG and fails on IPC.
        """
        try:
            destination = params.get("filename") or params.get("path")
            destination_path = Path(destination).expanduser().resolve() if destination else None
            reported_path = str(destination_path) if destination_path is not None else None
            if destination_path is not None:
                current = self._normalize_board_path(self._authoritative_board_path())
                if self._normalize_board_path(destination_path) == current:
                    # Same file: a plain save, never save_as.
                    destination_path = None
            result = self.ipc_backend.save_project(
                destination_path,
                overwrite=bool(params.get("overwrite", False)),
            )
            if result.get("success") and reported_path is not None:
                result["boardPath"] = reported_path
            return result
        except Exception as e:
            logger.error(f"IPC save_project error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_modify_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for modify_trace - mutates an existing track with real-time UI update.

        ``traceUuid`` is the schema name (src/tools/routing.ts); ``uuid`` is
        kept for JSON-RPC callers that predate the schema alignment (#403),
        matching the SWIG handler's same two-key lookup.
        """
        try:
            trace_uuid = params.get("traceUuid") or params.get("uuid")
            position = params.get("position")
            if not trace_uuid and not position:
                return {
                    "success": False,
                    "message": "Missing trace identifier",
                    "errorDetails": "Provide 'traceUuid' or 'position' to identify the trace",
                }
            return self.ipc_board_api.modify_track(
                uuid=trace_uuid,
                width=params.get("width"),
                layer=params.get("layer"),
                net_name=params.get("net"),
                position=position,
            )
        except Exception as e:
            logger.error(f"IPC modify_trace error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_delete_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for delete_trace - deletes from the live KiCad board (#553).

        This used to call the SWIG delete_trace, which edited the server's
        own copy of the board while KiCad kept the track, and the dispatcher
        still labelled the reply as a realtime IPC success. A "move" done as
        delete + route_trace then left the old copper in place and shorted
        nets on the live board.
        """
        try:
            if not hasattr(self.ipc_board_api, "delete_tracks"):
                return {
                    "success": False,
                    "message": "IPC backend does not support trace deletion on this installation",
                }
            return self.ipc_board_api.delete_tracks(
                uuid=params.get("traceUuid"),
                position=params.get("position"),
                net_name=params.get("net"),
                layer=params.get("layer"),
                include_vias=bool(params.get("includeVias", False)),
            )
        except Exception as e:
            logger.error(f"IPC delete_trace error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_copy_routing_pattern(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.ipc_routing_pattern import copy_live

        try:
            board = self.ipc_board_api._kicad.get_board()
            doc = board.document
            target = Path(doc.project.path) / doc.board_filename
        except Exception as exc:
            return {"success": False, "message": "No live PCB", "errorDetails": str(exc)}
        pinned = getattr(self, "session_board_path", None)
        if pinned and self._normalize_board_path(target) != self._normalize_board_path(pinned):
            return {"success": False, "message": "The live PCB does not match the pinned board"}
        return copy_live(board, params)

    def _ipc_query_zones(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_zones import query_zones

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            board = self.ipc_board_api._get_board()
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return query_zones(board, params)
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to query zones",
                "errorDetails": str(exc),
            }

    def _ipc_query_traces(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for query_traces - reads traces from the live KiCAD board."""
        try:
            net_name = params.get("net")
            layer_filter = params.get("layer")
            bbox = params.get("boundingBox")
            include_vias = params.get("includeVias", False)

            def point_in_bbox(point: Dict[str, Any]) -> bool:
                if not bbox:
                    return True
                unit_scale = {"inch": 25.4, "mil": 0.0254}.get(bbox.get("unit", "mm"), 1.0)
                x1 = bbox.get("x1", 0) * unit_scale
                y1 = bbox.get("y1", 0) * unit_scale
                x2 = bbox.get("x2", 0) * unit_scale
                y2 = bbox.get("y2", 0) * unit_scale
                low_x, high_x = sorted((x1, x2))
                low_y, high_y = sorted((y1, y2))
                return low_x <= point.get("x", 0) <= high_x and low_y <= point.get("y", 0) <= high_y

            traces = []
            for track in self.ipc_board_api.get_tracks():
                if net_name and track.get("net") != net_name:
                    continue

                layer = self._normalize_ipc_layer_name(track.get("layer", ""))
                if layer_filter and layer != layer_filter:
                    continue

                start = track.get("start", {})
                end = track.get("end", {})
                if bbox and not (point_in_bbox(start) or point_in_bbox(end)):
                    continue

                start_with_unit = {**start, "unit": "mm"}
                end_with_unit = {**end, "unit": "mm"}
                dx = end.get("x", 0) - start.get("x", 0)
                dy = end.get("y", 0) - start.get("y", 0)
                traces.append(
                    {
                        "uuid": track.get("id", ""),
                        "net": track.get("net", ""),
                        "netCode": track.get("netCode", 0),
                        "layer": layer,
                        "width": track.get("width", 0),
                        "start": start_with_unit,
                        "end": end_with_unit,
                        "length": (dx**2 + dy**2) ** 0.5,
                    }
                )

            result = {"success": True, "traceCount": len(traces), "traces": traces}

            if include_vias:
                vias = []
                for via in self.ipc_board_api.get_vias():
                    if net_name and via.get("net") != net_name:
                        continue
                    position = via.get("position", {})
                    if bbox and not point_in_bbox(position):
                        continue
                    vias.append(
                        {
                            "uuid": via.get("id", ""),
                            "position": {**position, "unit": "mm"},
                            "net": via.get("net", ""),
                            "netCode": via.get("netCode", 0),
                            "diameter": via.get("diameter", 0),
                            "drill": via.get("drill", 0),
                        }
                    )
                result["viaCount"] = len(vias)
                result["vias"] = vias

            return result
        except Exception as e:
            logger.error(f"IPC query_traces error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_export_dsn(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.specctra import export_specctra

        try:
            api = self.ipc_board_api
            active = api.get_open_board_path()
            if not active:
                from kipy.proto.common.types import DocumentType

                if len(api._kicad.get_open_documents(DocumentType.DOCTYPE_PCB)) == 0:
                    return self._ipc_no_open_board()
                return {"success": False, "message": "Cannot identify the open PCB"}
            target = self._normalize_board_path(active)
            for path in (
                self._authoritative_board_path(),
                params.get("boardPath"),
                params.get("pcbPath"),
            ):
                if path and self._normalize_board_path(path) != target:
                    return {"success": False, "message": "DSN target does not match the live PCB"}
            board = api._get_board()
            doc = board.document
            source = Path(doc.project.path) / doc.board_filename
            if self._normalize_board_path(source) != target:
                return {"success": False, "message": "Cached IPC board differs from the active PCB"}
            return export_specctra(source, params, board)
        except Exception as exc:
            return {"success": False, "message": "DSN export failed", "errorDetails": str(exc)}

    def _ipc_export_3d(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.export import ExportCommands

        try:
            board = self.ipc_board_api._get_board()
            if board is None:
                raise ConnectionError("KiCad returned no board")
        except Exception as exc:
            # A transport failure is not evidence that the file copy is current.
            try:
                from kipy.proto.common.types import DocumentType

                docs = self.ipc_board_api._kicad.get_open_documents(DocumentType.DOCTYPE_PCB)
                if len(docs) == 0:
                    return self._ipc_no_open_board()
            except Exception as probe_error:
                logger.warning(f"Cannot confirm open PCB documents: {probe_error}")
            return {"success": False, "message": "Cannot read live PCB", "errorDetails": str(exc)}
        return ExportCommands().export_3d(params, ipc_board=board)

    def _ipc_get_ratsnest(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.airwires import live_airwires

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            board = self.ipc_board_api._get_board()
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return live_airwires(board, params)
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to estimate ratsnest",
                "errorDetails": str(exc),
            }

    def _ipc_board_for_read(self) -> Any:
        """The live kipy board, or None when KiCad has no board open."""
        api = self.ipc_board_api
        getter = getattr(api, "_get_board", None) if api is not None else None
        if getter is None:
            return None
        try:
            return getter()
        except Exception as e:
            logger.info(f"IPC read found no open board: {e}")
            return None

    @staticmethod
    def _ipc_no_open_board() -> Dict[str, Any]:
        return {
            "success": False,
            "message": "No board open in the live KiCad",
            "_no_open_document": True,
        }

    def _ipc_export_bom(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.export import ExportCommands

        try:
            board = self.ipc_board_api._get_board()
        except Exception as exc:
            # _get_board wraps both missing documents and transport errors.
            # Only a confirmed empty document list permits a file export.
            try:
                from kipy.proto.common.types import DocumentType

                docs = self.ipc_board_api._kicad.get_open_documents(DocumentType.DOCTYPE_PCB)
                if len(docs) == 0:
                    return self._ipc_no_open_board()
            except Exception as probe_error:
                logger.warning(f"Cannot confirm open PCB documents: {probe_error}")
            return {
                "success": False,
                "message": "Failed to read live BOM",
                "errorDetails": str(exc),
            }
        if board is None:
            return self._ipc_no_open_board()
        return ExportCommands().export_bom(params, ipc_board=board)

    def _ipc_summarize_vias(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for summarize_vias: via census of the board open in KiCad."""
        from commands.via_summary import summarize_vias_ipc

        board = self._ipc_board_for_read()
        if board is None:
            return self._ipc_no_open_board()
        return summarize_vias_ipc(board, params)

    def _ipc_plot(self, kind: str, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.ipc_plots import plot_live

        try:
            board = self.ipc_board_api._get_board()
            if board is None:
                raise ConnectionError("KiCad returned no board")
        except Exception as exc:
            # A failed connection is not proof that there is no open document.
            try:
                from kipy.proto.common.types import DocumentType

                docs = self.ipc_board_api._kicad.get_open_documents(DocumentType.DOCTYPE_PCB)
                if len(docs) == 0:
                    return self._ipc_no_open_board()
            except Exception as probe_error:
                logger.warning(f"Cannot confirm open PCB documents: {probe_error}")
            return {"success": False, "message": "Cannot read live PCB", "errorDetails": str(exc)}
        return plot_live(board, kind, params)

    def _ipc_export_gerber(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_plot("gerber", params)

    def _ipc_export_pdf(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_plot("pdf", params)

    def _ipc_export_svg(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_plot("svg", params)

    def _ipc_summarize_net_copper(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for summarize_net_copper: one net's copper on the board open in KiCad."""
        from commands.net_copper import summarize_net_copper_ipc

        board = self._ipc_board_for_read()
        if board is None:
            return self._ipc_no_open_board()
        return summarize_net_copper_ipc(board, params)

    def _ipc_get_design_rules(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_design_rules import live_design_rules

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            try:
                board = self.ipc_board_api._get_board()
            except IPCConnectionError as exc:
                return {"success": False, "message": str(exc), "_no_open_document": True}
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return live_design_rules(board)
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to get design rules",
                "errorDetails": str(exc),
            }

    def _ipc_run_drc(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_drc(params, False)

    def _ipc_get_drc_violations(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_drc(params, True)

    def _ipc_drc(self, params: Dict[str, Any], list_violations: bool) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.drc import drc_target_matches, live_drc

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            if isinstance(path, str) and path and not drc_target_matches(path, params):
                return dict(success=False, message="DRC target does not match the active board")
            target = self._normalize_board_path(
                params.get("boardPath")
                or params.get("pcbPath")
                or self._authoritative_board_path()
                or path
            )
            if (
                self.ipc_board_api is None
                or not isinstance(path, str)
                or not path
                or self._normalize_board_path(path) != target
            ):
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            try:
                board = self.ipc_board_api._get_board()
            except IPCConnectionError as exc:
                return {"success": False, "message": str(exc), "_no_open_document": True}
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return live_drc(board, Path(path), params, list_violations)
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to run DRC",
                "errorDetails": str(exc),
            }

    def _ipc_check_courtyard_overlaps(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_courtyard import live_courtyards

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            try:
                board = self.ipc_board_api._get_board()
            except IPCConnectionError as exc:
                return {"success": False, "message": str(exc), "_no_open_document": True}
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return live_courtyards(board, params)
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to check courtyard overlaps",
                "errorDetails": str(exc),
            }

    def _ipc_check_clearance(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_check_clearance import live_check_clearance

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            try:
                board = self.ipc_board_api._get_board()
            except IPCConnectionError as exc:
                return {"success": False, "message": str(exc), "_no_open_document": True}
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return live_check_clearance(board, params)
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to check clearance",
                "errorDetails": str(exc),
            }

    @staticmethod
    def _ipc_origin_unavailable() -> Dict[str, Any]:
        return {
            "success": False,
            "message": "Cannot confirm the target board over IPC. Retry in KiCad; the file was not edited.",
        }

    def _ipc_set_board_origin(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for set_board_origin: the board open in KiCad."""
        from commands.board.origin import set_board_origin_ipc

        path = params.get("boardPath")
        pinned = getattr(self, "session_backend", None) == "ipc" and self._ipc_owns_live_board(path)
        if pinned:
            path = path or self.session_board_path
        if path and not self._ipc_board_path_matches(path):
            return self._ipc_origin_unavailable() if pinned else self._ipc_no_open_board()
        board = self._ipc_board_for_read()
        if board is None:
            return self._ipc_origin_unavailable() if path or pinned else self._ipc_no_open_board()
        if path:
            doc = board.document
            actual = os.path.join(doc.project.path, doc.board_filename)
            if self._normalize_board_path(actual) != self._normalize_board_path(path):
                return self._ipc_origin_unavailable()
        return set_board_origin_ipc(board, params)

    def _ipc_get_board_origin(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for get_board_origin: the board open in KiCad."""
        from commands.board.origin import get_board_origin_ipc

        path = params.get("boardPath")
        if path and not self._ipc_board_path_matches(path):
            return self._ipc_no_open_board()
        board = self._ipc_board_for_read()
        if board is None:
            return self._ipc_no_open_board()
        if path:
            doc = board.document
            actual = os.path.join(doc.project.path, doc.board_filename)
            if self._normalize_board_path(actual) != self._normalize_board_path(path):
                return self._ipc_no_open_board()
        return get_board_origin_ipc(board, params)

    def _ipc_get_nets_list(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for get_nets_list - gets nets with real-time data.

        ``includeStats`` / ``unit`` give the same per-net ``stats`` as the SWIG
        handler, computed from the live board's tracks and vias.
        ``ipc_board_api.get_tracks()`` returns straight segments only, so arc
        tracks are not counted on this path.
        """
        try:
            from commands.routing import length_unit_error, net_stats

            unit = params.get("unit") or "mm"
            unit_error = length_unit_error(unit)
            if unit_error:
                return unit_error

            nets = self.ipc_board_api.get_nets()
            if not params.get("includeStats", False):
                return {"success": True, "nets": nets, "count": len(nets)}

            tracks = [
                (
                    t["net"],
                    math.hypot(t["end"]["x"] - t["start"]["x"], t["end"]["y"] - t["start"]["y"]),
                )
                for t in self.ipc_board_api.get_tracks()
            ]
            vias = [v["net"] for v in self.ipc_board_api.get_vias()]
            stats = net_stats(tracks, vias, unit)
            empty = {"trackCount": 0, "trackLength": 0.0, "viaCount": 0}
            for net in nets:
                net["stats"] = dict(stats.get(net["name"], empty))
            return {"success": True, "nets": nets, "count": len(nets), "unit": unit}
        except Exception as e:
            logger.error(f"IPC get_nets_list error: {e}")
            return {"success": False, "message": str(e)}

    def _outline_command(self, operation, params, **kwargs):
        try:
            from kicad_api import outline

            return getattr(outline, operation)(self.ipc_board_api._get_board(), params, **kwargs)
        except Exception as e:
            return {"success": False, "message": str(e)}

    def _ipc_add_board_outline(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._outline_command("change_outline", params, replace=False)

    def _ipc_replace_board_outline(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._outline_command("change_outline", params, replace=True)

    def _ipc_clear_board_outline(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._outline_command("change_outline", None, replace=True)

    def _ipc_list_graphics(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._outline_command("list_graphics", params)

    def _ipc_update_graphic(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._outline_command("update_graphic", params)

    def _ipc_delete_graphic(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._outline_command("delete_graphic", params)

    def _ipc_add_mounting_hole(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._outline_command("add_mounting_hole", params)

    def _ipc_get_stackup(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from commands.stackup import read_live_stackup
        from kicad_api.base import ConnectionError as IPCConnectionError

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            board = self.ipc_board_api._get_board()
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return read_live_stackup(board, params)
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to get stackup",
                "errorDetails": str(exc),
            }

    def _ipc_get_layer_list(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Read enabled layer names without consulting a saved copy of a live board."""
        from kicad_api.base import ConnectionError as IPCConnectionError

        if self.ipc_board_api is None or not self._ipc_has_open_board():
            return {"success": False, "message": "No IPC board", "_no_open_document": True}
        try:
            layers = self.ipc_board_api.get_enabled_layers()

            return {"success": True, "layers": layers, "count": len(layers)}
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as e:
            logger.error(f"IPC get_layer_list error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_set_active_layer(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for set_active_layer - changes the PCB editor's active layer"""
        layer = params.get("layer")
        if not layer:
            return {
                "success": False,
                "message": "No layer specified",
                "errorDetails": "layer parameter is required",
            }
        try:
            return self.ipc_board_api.set_active_layer(layer)
        except Exception as e:
            logger.error(f"IPC set_active_layer error: {e}")
            return {
                "success": False,
                "message": "Failed to set active layer",
                "errorDetails": str(e),
            }

    def _ipc_rotate_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for rotate_component - rotates component with real-time UI update"""
        try:
            reference = params.get("reference", params.get("componentId", ""))
            angle = params.get("angle", params.get("rotation", 90))

            # Get current component to find its position
            components = self.ipc_board_api.list_components()
            target = None
            for comp in components:
                if comp.get("reference") == reference:
                    target = comp
                    break

            if not target:
                return {"success": False, "message": f"Component {reference} not found"}

            # Use angle as absolute rotation (matches schema description)
            new_rotation = angle % 360

            # Use move_component with new rotation (position stays the same)
            success = self.ipc_board_api.move_component(
                reference=reference,
                x=target.get("position", {}).get("x", 0),
                y=target.get("position", {}).get("y", 0),
                rotation=new_rotation,
            )

            return {
                "success": success,
                "message": (
                    f"Rotated component {reference} by {angle}° (visible in KiCAD UI)"
                    if success
                    else "Failed to rotate component"
                ),
                "newRotation": new_rotation,
            }
        except Exception as e:
            logger.error(f"IPC rotate_component error: {e}")
            return {"success": False, "message": str(e)}

    def _ipc_get_component_properties(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for get_component_properties - gets detailed component info"""
        try:
            reference = params.get("reference", params.get("componentId", ""))

            if self.ipc_board_api is None:
                return {"success": False, "message": "No IPC board", "_no_open_document": True}
            target = self.ipc_board_api.get_component_properties(reference)
            if target is None:
                if not self._ipc_has_open_board():
                    return {
                        "success": False,
                        "message": "No board open in the live KiCad",
                        "_no_open_document": True,
                    }
                return {"success": False, "message": f"Component {reference} not found"}

            return {"success": True, "component": target}
        except Exception as e:
            logger.error(f"IPC get_component_properties error: {e}")
            return {
                "success": False,
                "message": str(e),
                "_no_open_document": not self._ipc_has_open_board(),
            }

    def _ipc_pad_query(self, command: str, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_pad_queries import query_pads

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            doc = self.ipc_board_api._get_board().document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return query_pads(self.ipc_board_api, command, params)
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {
                "success": False,
                "message": f"Failed to read {command}",
                "errorDetails": str(exc),
            }

    def _ipc_get_net_pads(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_pad_query("get_net_pads", params)

    def _ipc_get_pad_position(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_pad_query("get_pad_position", params)

    def _ipc_get_pads(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._ipc_pad_query("get_pads", params)

    def _ipc_get_component_geometry(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from kicad_api.base import ConnectionError as IPCConnectionError
        from utils.ipc_geometry import component_geometry

        try:
            path = self.ipc_backend.get_open_board_path() if self.ipc_backend else None
            target = self._normalize_board_path(self._authoritative_board_path() or path)
            if self.ipc_board_api is None or not path or self._normalize_board_path(path) != target:
                return {
                    "success": False,
                    "message": "No matching IPC board",
                    "_no_open_document": True,
                }
            board = self.ipc_board_api._get_board()
            doc = board.document
            if (
                self._normalize_board_path(os.path.join(doc.project.path, doc.board_filename))
                != target
            ):
                return {
                    "success": False,
                    "message": "Cached IPC board differs from the active document",
                }
            return component_geometry(board, params)
        except IPCConnectionError as exc:
            return {"success": False, "message": str(exc), "_no_open_document": True}
        except Exception as exc:
            return {
                "success": False,
                "message": "Failed to get component geometry",
                "errorDetails": str(exc),
            }

    def _ipc_get_component_pads(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for get_component_pads - reads pads from the live KiCad board (#597)."""
        reference = params.get("reference")
        if not reference:
            return {
                "success": False,
                "message": "Missing reference",
                "errorDetails": "reference parameter is required",
            }
        try:
            component = self.ipc_board_api.get_component_pads(reference)
        except Exception as e:
            logger.error(f"IPC get_component_pads error: {e}")
            return {
                "success": False,
                "message": "Failed to get component pads",
                "errorDetails": str(e),
                "_no_open_document": not self._ipc_has_open_board(),
            }
        if component is None:
            if not self._ipc_has_open_board():
                return {
                    "success": False,
                    "message": "No board open in the live KiCad",
                    "_no_open_document": True,
                }
            return {
                "success": False,
                "message": "Component not found",
                "errorDetails": f"Could not find component: {reference}",
            }
        return {
            "success": True,
            "reference": reference,
            "componentPosition": component["componentPosition"],
            "padCount": len(component["pads"]),
            "pads": component["pads"],
        }

    def _ipc_set_footprint_type(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """IPC handler for set_footprint_type.

        Sets the placement type (through_hole / smd / unspecified) and optional
        exclusion flags on a footprint via the kipy proto API, so the change is
        visible in the KiCAD UI without a manual reload.

        Falls back to the SWIG path if the IPC footprint lookup fails, because
        kipy's Footprint wrapper does not always expose a ``not_in_schematic``
        setter depending on the installed kipy version.
        """
        try:
            reference = params.get("reference", params.get("componentId", ""))
            fp_type = params.get("type")

            if fp_type not in ("smd", "through_hole", "unspecified"):
                return {
                    "success": False,
                    "message": "Invalid type",
                    "errorDetails": "type must be one of: smd, through_hole, unspecified",
                }

            board = self.ipc_board_api._get_board()
            footprints = board.get_footprints()

            target_fp = None
            for fp in footprints:
                if fp.reference_field and fp.reference_field.text.value == reference:
                    target_fp = fp
                    break

            if not target_fp:
                return {"success": False, "message": f"Component {reference} not found"}

            try:
                from kipy.proto.board.board_types_pb2 import FootprintMountingStyle

                style_map = {
                    "through_hole": FootprintMountingStyle.FMS_THROUGH_HOLE,
                    "smd": FootprintMountingStyle.FMS_SMD,
                    "unspecified": FootprintMountingStyle.FMS_UNSPECIFIED,
                }
                target_fp.proto.attributes.mounting_style = style_map[fp_type]

                if "exclude_from_pos_files" in params:
                    target_fp.proto.attributes.exclude_from_position_files = bool(
                        params["exclude_from_pos_files"]
                    )
                if "exclude_from_bom" in params:
                    target_fp.proto.attributes.exclude_from_bill_of_materials = bool(
                        params["exclude_from_bom"]
                    )
                if "not_in_schematic" in params:
                    target_fp.proto.attributes.not_in_schematic = bool(params["not_in_schematic"])

                commit = board.begin_commit()
                board.update_items([target_fp])
                board.push_commit(commit, f"Set footprint type for {reference}")

                return {
                    "success": True,
                    "message": f"Updated footprint type for {reference} (visible in KiCAD UI)",
                    "component": {
                        "reference": reference,
                        "type": fp_type,
                        "exclude_from_pos_files": target_fp.proto.attributes.exclude_from_position_files,  # noqa: E501
                        "exclude_from_bom": target_fp.proto.attributes.exclude_from_bill_of_materials,
                        "not_in_schematic": target_fp.proto.attributes.not_in_schematic,
                    },
                    "_backend": "ipc",
                    "_realtime": True,
                }

            except Exception as ipc_err:
                # Do not write the server's copy instead: KiCad holds the board, and
                # a later save of either copy would drop the other's changes.
                return {
                    "success": False,
                    "message": f"KiCad did not apply the footprint type for {reference}",
                    "errorDetails": str(ipc_err),
                }

        except Exception as e:
            logger.error(f"IPC set_footprint_type error: {e}")
            return {"success": False, "message": str(e)}

    # =========================================================================
    # Legacy IPC command handlers (explicit ipc_* commands)

    def _backend_version(self) -> str:
        backend = getattr(self, "ipc_backend", None)
        if not backend:
            return "N/A"
        if IPC_ONLY:
            # get_version() reports the client API version, which can be
            # unknown on newer KiCad builds. Ask the running editor instead.
            version = backend.running_kicad_version()
            if version:
                return ".".join(map(str, version))
        return backend.get_version()

    def _handle_warmup(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Force full pcbnew/wxApp initialisation.

        On macOS the wxApp singleton is created lazily on the first
        pcbnew operation that needs it (not on ``import pcbnew``).
        That first call can take 55-65 s outside the KiCad GUI, which
        exceeds the 30 s default MCP-client tool-call timeout.

        This handler is called by the TypeScript server during startup
        (with a 120 s timeout) so the cost is paid before any user
        tools are registered with the MCP client.
        """
        import time

        if IPC_ONLY:
            return {
                "success": True,
                "version": self._backend_version(),
                "elapsed_s": 0,
                "_backend": "ipc",
            }
        start = time.monotonic()
        try:
            # pcbnew.BOARD() triggers wxApp creation on macOS.
            # GetBuildVersion() alone is too cheap — it doesn't
            # force the wxWidgets event loop to materialise.
            board = pcbnew.BOARD()
            del board
            ver = pcbnew.GetBuildVersion()
            elapsed = time.monotonic() - start
            logger.info(f"Warm-up complete: pcbnew {ver} ({elapsed:.1f}s)")
            return {"success": True, "version": ver, "elapsed_s": round(elapsed, 1)}
        except Exception as exc:
            elapsed = time.monotonic() - start
            logger.error(f"Warm-up failed after {elapsed:.1f}s: {exc}")
            return {"success": False, "message": str(exc), "elapsed_s": round(elapsed, 1)}

    # =========================================================================

    def _handle_get_backend_info(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get information about the current backend"""
        if KiCADProcessManager.is_running():
            self._try_enable_ipc_backend()
        status = self._backend_status()
        return {
            "success": True,
            **status,
            "version": self._backend_version(),
            "message": (
                "Using IPC backend with real-time UI sync"
                if status["backend"] == "ipc"
                else "Using SWIG backend (requires manual reload)"
            ),
        }

    def _handle_get_backend_state(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Return the MCP/KiCad backend state and currently loaded file state."""
        if KiCADProcessManager.is_running():
            self._try_enable_ipc_backend()

        status = self._backend_status()
        board_path = self._authoritative_board_path()
        project_path = self._current_project_file_path(board_path)
        dirty_state = self._dirty_state(board_path)
        loaded_board = board_path is not None
        loaded_project = project_path is not None

        return {
            "success": True,
            "backend": status["backend"],
            "realtime": status["realtime_sync"],
            "realtime_sync": status["realtime_sync"],
            "ipcConnected": status["ipc_connected"],
            "ipc_connected": status["ipc_connected"],
            "loadedProject": loaded_project,
            "loadedBoard": loaded_board,
            "projectPath": project_path,
            "boardPath": board_path,
            "sessionBackend": getattr(self, "session_backend", None),
            "sessionBoardPath": getattr(self, "session_board_path", None),
            "dirty": dirty_state["dirty"],
            "dirtyReason": dirty_state["dirtyReason"],
            "diskChangedExternally": dirty_state["diskChangedExternally"],
            "message": (
                f"{status['backend']} backend; "
                f"{'board loaded' if loaded_board else 'no board loaded'}"
            ),
        }

    def _handle_ipc_add_track(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a track using IPC backend (real-time)"""
        if not self.use_ipc or not self.ipc_board_api:
            return {"success": False, "message": "IPC backend not available"}

        try:
            success = self.ipc_board_api.add_track(
                start_x=params.get("startX", 0),
                start_y=params.get("startY", 0),
                end_x=params.get("endX", 0),
                end_y=params.get("endY", 0),
                width=params.get("width", 0.25),
                layer=params.get("layer", "F.Cu"),
                net_name=params.get("net"),
            )
            return {
                "success": success,
                "message": (
                    "Track added (visible in KiCAD UI)" if success else "Failed to add track"
                ),
                "realtime": True,
            }
        except Exception as e:
            logger.error(f"Error adding track via IPC: {e}")
            return {"success": False, "message": str(e)}

    def _handle_ipc_add_via(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a via using IPC backend (real-time)"""
        if not self.use_ipc or not self.ipc_board_api:
            return {"success": False, "message": "IPC backend not available"}

        try:
            success = self.ipc_board_api.add_via(
                x=params.get("x", 0),
                y=params.get("y", 0),
                diameter=params.get("diameter", 0.8),
                drill=params.get("drill", 0.4),
                net_name=params.get("net"),
                via_type=params.get("type", "through"),
            )
            return {
                "success": success,
                "message": ("Via added (visible in KiCAD UI)" if success else "Failed to add via"),
                "realtime": True,
            }
        except Exception as e:
            logger.error(f"Error adding via via IPC: {e}")
            return {"success": False, "message": str(e)}

    def _handle_ipc_add_text(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add text using IPC backend (real-time)"""
        if not self.use_ipc or not self.ipc_board_api:
            return {"success": False, "message": "IPC backend not available"}

        return {**self._ipc_add_text(params), "realtime": True}

    def _handle_ipc_list_components(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List components using IPC backend"""
        if not self.use_ipc or not self.ipc_board_api:
            return {"success": False, "message": "IPC backend not available"}

        try:
            components = self.ipc_board_api.list_components()
            return {"success": True, "components": components, "count": len(components)}
        except Exception as e:
            logger.error(f"Error listing components via IPC: {e}")
            return {"success": False, "message": str(e)}

    def _handle_ipc_get_tracks(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get tracks using IPC backend"""
        if not self.use_ipc or not self.ipc_board_api:
            return {"success": False, "message": "IPC backend not available"}

        try:
            tracks = self.ipc_board_api.get_tracks()
            return {"success": True, "tracks": tracks, "count": len(tracks)}
        except Exception as e:
            logger.error(f"Error getting tracks via IPC: {e}")
            return {"success": False, "message": str(e)}

    def _handle_ipc_get_vias(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get vias using IPC backend"""
        if not self.use_ipc or not self.ipc_board_api:
            return {"success": False, "message": "IPC backend not available"}

        try:
            vias = self.ipc_board_api.get_vias()
            return {"success": True, "vias": vias, "count": len(vias)}
        except Exception as e:
            logger.error(f"Error getting vias via IPC: {e}")
            return {"success": False, "message": str(e)}

    def _handle_ipc_save_board(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Save board using IPC backend.

        Explicit ipc_* commands deliberately bypass the session pin (#223) —
        the caller is asking for IPC by name. In a SWIG-pinned session this
        can overwrite SWIG-side edits with the GUI's board state, so warn.
        """
        if not self.use_ipc or not self.ipc_board_api:
            return {"success": False, "message": "IPC backend not available"}

        result_note = None
        if getattr(self, "session_backend", None) == "swig":
            logger.warning(
                "ipc_save_board called in a SWIG-pinned session — this bypasses "
                "the session pin and may overwrite SWIG edits with the GUI "
                "board state (#223)"
            )
            result_note = (
                "session is pinned to swig; ipc_save_board bypassed the pin and "
                "saved the GUI's board state, which may not include SWIG-side edits"
            )

        try:
            success = self.ipc_board_api.save()
            result = {
                "success": success,
                "message": "Board saved" if success else "Failed to save board",
            }
            if result_note:
                result.setdefault("warnings", []).append(result_note)
            return result
        except Exception as e:
            logger.error(f"Error saving board via IPC: {e}")
            return {"success": False, "message": str(e)}

    # JLCPCB API handlers

    def _handle_download_jlcpcb_database(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Download the JLCPCB parts catalog from a prebuilt source (issue #199).

        Layered strategy (see commands.jlcpcb_downloader): CDFER single-file
        SQLite (primary, no 7z) -> yaqwsx split-7z (fallback) -> official JLCPCB
        API (optional, if credentials set). Replaces the broken JLCSearch
        offset-pagination download.
        """
        from commands import jlcpcb_downloader

        try:
            force = params.get("force", False)
            prefer_source = params.get("source")  # optional: cdfer|yaqwsx|official

            stats = self.jlcpcb_parts.get_database_stats()
            if stats["total_parts"] > 0 and not force:
                return {
                    "success": False,
                    "message": "Database already exists. Use force=true to re-download.",
                    "stats": stats,
                }

            # The prebuilt paths recreate jlcpcb_parts.db on disk, so the open
            # manager connection must be released first (Windows file locking),
            # then reopened on the freshly written database.
            self.jlcpcb_parts.close()

            result = jlcpcb_downloader.download_database(
                force=force,
                prefer_source=prefer_source,
                progress=lambda msg: logger.info(msg),
            )

            # Reopen the manager on the new database regardless of outcome.
            self.jlcpcb_parts = JLCPCBPartsManager()

            if not result.get("success"):
                return result

            # Refresh counts from the reopened manager (authoritative).
            stats = self.jlcpcb_parts.get_database_stats()
            result["total_parts"] = stats["total_parts"]
            result["basic_parts"] = stats["basic_parts"]
            result["extended_parts"] = stats["extended_parts"]
            result["db_path"] = stats["db_path"]
            return result

        except Exception as e:
            logger.error(f"Error downloading JLCPCB database: {e}", exc_info=True)
            # Best-effort: ensure the manager is usable after a failure.
            try:
                self.jlcpcb_parts = JLCPCBPartsManager()
            except Exception:
                pass
            return {
                "success": False,
                "message": f"Failed to download database: {str(e)}",
            }

    def _handle_search_jlcpcb_parts(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Search JLCPCB parts database"""
        try:
            query = params.get("query")
            category = params.get("category")
            package = params.get("package")
            library_type = params.get("library_type", "All")
            manufacturer = params.get("manufacturer")
            in_stock = params.get("in_stock", True)
            limit = params.get("limit", 20)

            # Adjust library_type filter
            if library_type == "All":
                library_type = None

            parts = self.jlcpcb_parts.search_parts(
                query=query,
                category=category,
                package=package,
                library_type=library_type,
                manufacturer=manufacturer,
                in_stock=in_stock,
                limit=limit,
            )

            # Add price breaks and footprints to each part
            for part in parts:
                if part.get("price_json"):
                    try:
                        part["price_breaks"] = json.loads(part["price_json"])
                    except:
                        part["price_breaks"] = []

            return {"success": True, "parts": parts, "count": len(parts)}

        except Exception as e:
            logger.error(f"Error searching JLCPCB parts: {e}", exc_info=True)
            return {"success": False, "message": f"Search failed: {str(e)}"}

    def _handle_get_jlcpcb_part(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get detailed information for a specific JLCPCB part.

        Prefers a real-time lookup via the Open Platform API (live stock + tiered
        pricing) when credentials are configured; otherwise, or if the live call
        fails, falls back to the local snapshot database. ``source`` in the result
        reports which backend answered ("live-api" vs "local-db").
        """
        try:
            lcsc_number = params.get("lcsc_number")
            if not lcsc_number:
                return {"success": False, "message": "Missing lcsc_number parameter"}

            part = None
            source = "local-db"

            # 1) Real-time API path (only when credentials are present).
            if self.jlcpcb_client.has_credentials():
                try:
                    part = self.jlcpcb_client.get_part_by_lcsc(lcsc_number)
                    if part:
                        source = "live-api"
                        # The live detail response omits manufacturer; backfill it
                        # from the local snapshot row when one is available so the
                        # rendered "Manufacturer:" line is never blank.
                        if not part.get("manufacturer"):
                            local = self.jlcpcb_parts.get_part_info(lcsc_number)
                            if local and local.get("manufacturer"):
                                part["manufacturer"] = local["manufacturer"]
                except Exception as api_err:
                    logger.warning(
                        f"Live JLCPCB lookup for {lcsc_number} failed, "
                        f"falling back to local DB: {api_err}"
                    )

            # 2) Local snapshot fallback.
            if not part:
                part = self.jlcpcb_parts.get_part_info(lcsc_number)

            if not part:
                return {"success": False, "message": f"Part not found: {lcsc_number}"}

            # Get suggested KiCAD footprints
            footprints = self.jlcpcb_parts.map_package_to_footprint(part.get("package", ""))

            return {"success": True, "part": part, "source": source, "footprints": footprints}

        except Exception as e:
            logger.error(f"Error getting JLCPCB part: {e}", exc_info=True)
            return {"success": False, "message": f"Failed to get part info: {str(e)}"}

    def _handle_get_jlcpcb_database_stats(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get statistics about JLCPCB database"""
        try:
            stats = self.jlcpcb_parts.get_database_stats()
            return {"success": True, "stats": stats}

        except Exception as e:
            logger.error(f"Error getting database stats: {e}", exc_info=True)
            return {"success": False, "message": f"Failed to get stats: {str(e)}"}

    def _handle_suggest_jlcpcb_alternatives(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Suggest alternative JLCPCB parts"""
        try:
            lcsc_number = params.get("lcsc_number")
            limit = params.get("limit", 5)

            if not lcsc_number:
                return {"success": False, "message": "Missing lcsc_number parameter"}

            # Get original part for price comparison
            original_part = self.jlcpcb_parts.get_part_info(lcsc_number)
            reference_price = None
            if original_part and original_part.get("price_breaks"):
                try:
                    reference_price = float(original_part["price_breaks"][0].get("price", 0))
                except:
                    pass

            alternatives = self.jlcpcb_parts.suggest_alternatives(lcsc_number, limit)

            # Add price breaks to alternatives
            for part in alternatives:
                if part.get("price_json"):
                    try:
                        part["price_breaks"] = json.loads(part["price_json"])
                    except:
                        part["price_breaks"] = []

            return {
                "success": True,
                "alternatives": alternatives,
                "reference_price": reference_price,
            }

        except Exception as e:
            logger.error(f"Error suggesting alternatives: {e}", exc_info=True)
            return {
                "success": False,
                "message": f"Failed to suggest alternatives: {str(e)}",
            }

    def _handle_enrich_datasheets(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Enrich schematic Datasheet fields from LCSC numbers"""
        try:
            from pathlib import Path

            schematic_path = params.get("schematic_path")
            if not schematic_path:
                return {"success": False, "message": "Missing schematic_path parameter"}
            dry_run = params.get("dry_run", False)
            manager = DatasheetManager()
            return manager.enrich_schematic(Path(schematic_path), dry_run=dry_run)
        except Exception as e:
            logger.error(f"Error enriching datasheets: {e}", exc_info=True)
            return {
                "success": False,
                "message": f"Failed to enrich datasheets: {str(e)}",
            }

    def _handle_get_datasheet_url(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Return LCSC datasheet and product URLs for a part number"""
        try:
            lcsc = params.get("lcsc", "")
            if not lcsc:
                return {"success": False, "message": "Missing lcsc parameter"}
            manager = DatasheetManager()
            datasheet_url = manager.get_datasheet_url(lcsc)
            product_url = manager.get_product_url(lcsc)
            if not datasheet_url:
                return {"success": False, "message": f"Invalid LCSC number: {lcsc}"}
            norm = manager._normalize_lcsc(lcsc)
            return {
                "success": True,
                "lcsc": norm,
                "datasheet_url": datasheet_url,
                "product_url": product_url,
            }
        except Exception as e:
            logger.error(f"Error getting datasheet URL: {e}", exc_info=True)
            return {
                "success": False,
                "message": f"Failed to get datasheet URL: {str(e)}",
            }


def _attach_internal_request_id(response: Any, request_id: Any) -> Any:
    """Echo the TypeScript bridge's requestId without mutating command results.

    The Node side correlates responses to requests by this ID (#373): without
    it, a response arriving after its request timed out was delivered to
    whichever request was pending next, silently resolving command B with
    command A's result and desyncing every response after it. Uncorrelated
    responses (no ID, e.g. the ready marker) pass through untouched.
    """
    if request_id is None or not isinstance(response, dict):
        return response
    return {**response, "_requestId": request_id}


def _write_response(response_fd: Any, response: Any) -> None:
    """Write a JSON response to the original stdout fd.

    All response output goes through this function so that stray C-level
    writes from pcbnew (warnings, diagnostics) never corrupt the JSON
    framing seen by the TypeScript host.
    """
    payload = json.dumps(response) + "\n"
    os.write(response_fd, payload.encode("utf-8"))


def main() -> None:
    """Main entry point"""
    # --- Redirect stdout so pcbnew C++ noise never reaches the TS host ---
    # Save the real stdout fd for our exclusive JSON response channel.
    _response_fd = os.dup(1)
    # Point fd 1 (C-level stdout) at stderr so that any printf / std::cout
    # output from pcbnew or other C extensions is visible in logs but does
    # NOT corrupt the JSON stream the TypeScript side is parsing.
    os.dup2(2, 1)
    # Also redirect Python-level stdout to stderr for the same reason.
    sys.stdout = sys.stderr

    logger.info("Starting KiCAD interface...")
    interface = KiCADInterface()
    # Signal to the TypeScript server that the stdin loop is live.
    _write_response(_response_fd, {"type": "ready"})

    try:
        logger.info("Processing commands from stdin...")
        # Process commands from stdin
        for line in sys.stdin:
            try:
                # Parse command
                logger.debug(f"Received input: {line.strip()}")
                internal_request_id = None
                rpc_request_id = None
                is_jsonrpc = False
                command_name: Optional[str] = None
                command_data = json.loads(line)

                # Check if this is JSON-RPC 2.0 format
                if "jsonrpc" in command_data and command_data["jsonrpc"] == "2.0":
                    logger.info("Detected JSON-RPC 2.0 format message")
                    is_jsonrpc = True
                    method = command_data.get("method")
                    params = command_data.get("params", {})
                    request_id = command_data.get("id")
                    rpc_request_id = request_id

                    # Handle MCP protocol methods
                    if method == "initialize":
                        logger.info("Handling MCP initialize")
                        response = {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "protocolVersion": "2025-06-18",
                                "capabilities": {
                                    "tools": {"listChanged": True},
                                    "resources": {
                                        "subscribe": False,
                                        "listChanged": True,
                                    },
                                },
                                "serverInfo": {
                                    "name": "kicad-mcp-server",
                                    "title": "KiCAD PCB Design Assistant",
                                    "version": "2.10.0",
                                },
                                "instructions": "AI-assisted PCB design with KiCAD. Use tools to create projects, design boards, place components, route traces, and export manufacturing files.",
                            },
                        }
                    elif method == "tools/list":
                        logger.info("Handling MCP tools/list")
                        # Return list of available tools with proper schemas
                        tools = []
                        for cmd_name in interface.command_routes.keys():
                            if cmd_name in TOOL_SCHEMAS:
                                # Enrich the existing schema with IPC annotation data
                                # (adds description/blocking hints where the schema lacks them)
                                tool_def = _annotation_loader.enrich_schema(
                                    cmd_name, TOOL_SCHEMAS[cmd_name]
                                )
                                tools.append(tool_def)
                            else:
                                # Build a best-effort schema from IPC annotations
                                ann_desc = _annotation_loader.description(cmd_name)
                                if ann_desc:
                                    logger.debug(f"Using IPC annotation for tool: {cmd_name}")
                                else:
                                    logger.warning(f"No schema or annotation for tool: {cmd_name}")
                                tools.append(
                                    _annotation_loader.enrich_schema(
                                        cmd_name,
                                        {
                                            "name": cmd_name,
                                            "description": ann_desc or f"KiCAD command: {cmd_name}",
                                            "inputSchema": {
                                                "type": "object",
                                                "properties": {},
                                            },
                                        },
                                    )
                                )

                        logger.info(f"Returning {len(tools)} tools")
                        response = {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {"tools": tools},
                        }
                    elif method == "tools/call":
                        logger.info("Handling MCP tools/call")
                        tool_name = params.get("name")
                        tool_params = params.get("arguments", {})
                        command_name = tool_name

                        # Execute the command
                        result = interface.handle_command(tool_name, tool_params)

                        response = {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {"content": [{"type": "text", "text": json.dumps(result)}]},
                        }
                    elif method == "resources/list":
                        logger.info("Handling MCP resources/list")
                        # Return list of available resources
                        response = {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {"resources": RESOURCE_DEFINITIONS},
                        }
                    elif method == "resources/read":
                        logger.info("Handling MCP resources/read")
                        resource_uri = params.get("uri")

                        if not resource_uri:
                            response = {
                                "jsonrpc": "2.0",
                                "id": request_id,
                                "error": {
                                    "code": -32602,
                                    "message": "Missing required parameter: uri",
                                },
                            }
                        else:
                            # Read the resource
                            resource_data = handle_resource_read(resource_uri, interface)

                            response = {
                                "jsonrpc": "2.0",
                                "id": request_id,
                                "result": resource_data,
                            }
                    else:
                        logger.error(f"Unknown JSON-RPC method: {method}")
                        response = {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "error": {
                                "code": -32601,
                                "message": f"Method not found: {method}",
                            },
                        }
                else:
                    # Handle legacy custom format
                    logger.info("Detected custom format message")
                    command = command_data.get("command")
                    params = command_data.get("params", {})
                    internal_request_id = command_data.get("requestId")
                    command_name = command

                    if not command:
                        logger.error("Missing command field")
                        response = {
                            "success": False,
                            "message": "Missing command",
                            "errorDetails": "The command field is required",
                        }
                    else:
                        # Handle command
                        response = interface.handle_command(command, params)

                # Send response via the clean fd (immune to pcbnew stdout noise)
                response = _attach_internal_request_id(response, internal_request_id)
                logger.debug(f"Sending response: {response}")
                _write_response(_response_fd, response)

            except json.JSONDecodeError as e:
                logger.error(f"Invalid JSON input: {str(e)}")
                response = {
                    "success": False,
                    "message": "Invalid JSON input",
                    "errorDetails": str(e),
                }
                _write_response(_response_fd, response)

            except Exception as e:
                # One bad request must not take the worker down (#405).
                # Errors raised inside a handler are already answered by
                # handle_command; what reaches here escaped while the
                # response was being built or written -- a result value
                # json.dumps rejects, a request whose JSON is valid but is not
                # an object -- and used to fall through to the sys.exit(1)
                # below, failing every later call with "Python process for
                # KiCAD scripting is not running".
                logger.error(
                    f"Unhandled error while processing {command_name or 'request'}: "
                    f"{e}\n{traceback.format_exc()}"
                )
                what = f"command {command_name!r}" if command_name else "request"
                message = f"Internal error while processing {what}: {type(e).__name__}: {e}"
                if is_jsonrpc:
                    response = {
                        "jsonrpc": "2.0",
                        "id": rpc_request_id,
                        "error": {"code": -32603, "message": message},
                    }
                else:
                    response = _attach_internal_request_id(
                        {
                            "success": False,
                            "message": message,
                            "errorDetails": str(e),
                        },
                        internal_request_id,
                    )
                # If this write fails as well, the response channel itself is
                # broken (the host is gone) and the outer handler exits.
                _write_response(_response_fd, response)

    except KeyboardInterrupt:
        logger.info("KiCAD interface stopped")
        sys.exit(0)

    except Exception as e:
        # Only failures outside a single request reach here now: stdin
        # itself failing, or the response channel being unwritable.
        logger.error(f"Unexpected error: {str(e)}\n{traceback.format_exc()}")
        sys.exit(1)


if __name__ == "__main__":
    main()
