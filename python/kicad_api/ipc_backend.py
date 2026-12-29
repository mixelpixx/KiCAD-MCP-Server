"""
IPC API Backend (KiCAD 9.0+)

Uses the official kicad-python library for inter-process communication
with a running KiCAD instance. This enables REAL-TIME UI synchronization.

Note: Requires KiCAD to be running with IPC server enabled:
    Preferences > Plugins > Enable IPC API Server

Key Benefits over SWIG:
- Changes appear instantly in KiCAD UI (no reload needed)
- Transaction support for undo/redo
- Stable API that won't break between versions
- Multi-language support
"""

import logging
import math
import os
import platform
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from kicad_api.base import APINotAvailableError, BoardAPI, ConnectionError, KiCADBackend
from utils.project_settings_guard import preserve_project_settings
from utils.trace import check_trace_point

logger = logging.getLogger(__name__)

# Hard wall-clock cap for a single IPC connection attempt. kipy dials with
# pynng's block_on_dial=True, which has NO timeout (only send/recv are capped),
# so if KiCad's GUI thread is busy (e.g. reloading a library we just wrote to,
# or any modal/progress state) and not servicing its socket, a connect can hang
# until the client's ~240s watchdog fires. Bounding it here turns that into a
# fast fall-back to the SWIG/file backend instead of an apparent freeze.
IPC_CONNECT_TIMEOUT_S = float(os.getenv("KICAD_IPC_CONNECT_TIMEOUT", "5"))

# Unit conversion constant: KiCAD IPC uses nanometers internally
MM_TO_NM = 1_000_000
INCH_TO_NM = 25_400_000

# kipy's BoardLayer values. str(fp.layer) is "3" or "34", not "F.Cu" or "B.Cu".
# Inner copper is 4..33 (In1.Cu .. In30.Cu). These numbers are the protobuf
# contract, so they do not depend on importing kipy.
_IPC_LAYER_BY_NUMBER: Dict[int, str] = {
    3: "F.Cu",
    **{3 + index: f"In{index}.Cu" for index in range(1, 31)},
    34: "B.Cu",
    35: "B.Adhes",
    36: "F.Adhes",
    37: "B.Paste",
    38: "F.Paste",
    39: "B.SilkS",
    40: "F.SilkS",
    41: "B.Mask",
    42: "F.Mask",
    43: "Dwgs.User",
    44: "Cmts.User",
    45: "Eco1.User",
    46: "Eco2.User",
    47: "Edge.Cuts",
    48: "Margin",
    49: "B.CrtYd",
    50: "F.CrtYd",
    51: "B.Fab",
    52: "F.Fab",
}


class IPCRequestError(ValueError):
    """A request the IPC backend refuses before changing the board."""


class InvalidLayerError(IPCRequestError):
    """A layer name that does not fit the request (not copper, not a side, unknown)."""


# KiCad's default display names that differ from the canonical name kipy's enum
# is built from. KiCad 10.0.6+ resolves them itself through get_layer_by_name.
_KICAD_DEFAULT_LAYER_NAMES = {
    "F.Silkscreen": "F.SilkS",
    "B.Silkscreen": "B.SilkS",
    "F.Courtyard": "F.CrtYd",
    "B.Courtyard": "B.CrtYd",
    "F.Adhesive": "F.Adhes",
    "B.Adhesive": "B.Adhes",
    "User.Drawings": "Dwgs.User",
    "User.Comments": "Cmts.User",
    "User.Eco1": "Eco1.User",
    "User.Eco2": "Eco2.User",
}


def _lookup_board_layer(board: Any, layer_name: str) -> int:
    """Resolve a layer name to kipy's BoardLayer value, or BL_UNDEFINED.

    ``board.get_layer_by_name`` also resolves the board's own names for its
    layers (e.g. "top_layer" on KiCad's pic_programmer demo), but only on
    KiCad 10.0.6+. Older versions fall back to KiCad's default display names
    (F.Silkscreen) and canonical names (F.SilkS), whose kipy enum names follow
    the latter (In3.Cu -> BL_In3_Cu).
    """
    from kipy.proto.board.board_types_pb2 import BoardLayer

    name = str(layer_name)
    try:
        layer = board.get_layer_by_name(name)
        if layer != BoardLayer.BL_UNDEFINED:
            return int(layer)
    except Exception:
        pass
    name = _KICAD_DEFAULT_LAYER_NAMES.get(name, name)
    enum_name = "BL_" + name.replace(".", "_")
    if enum_name in BoardLayer.keys():
        return int(BoardLayer.Value(enum_name))
    return int(BoardLayer.BL_UNDEFINED)


def _copper_layer(board: Any, layer_name: str, *, require_enabled: bool = False) -> int:
    """BoardLayer value of an enabled copper layer, or raise InvalidLayerError."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    layer = _lookup_board_layer(board, layer_name)
    if layer == BoardLayer.BL_UNDEFINED or not BoardLayer.Name(layer).endswith("_Cu"):
        raise InvalidLayerError(
            f"'{layer_name}' is not a copper layer (expected F.Cu, B.Cu, In1.Cu..In30.Cu "
            "or the board's own name for one)"
        )
    try:
        enabled = {int(lid) for lid in board.get_enabled_layers()}
    except Exception:
        if require_enabled:
            raise
        enabled = set()
    if (enabled or require_enabled) and layer not in enabled:
        raise InvalidLayerError(f"Layer '{layer_name}' is not enabled on this board")
    return layer


def _footprint_side_is_back(board: Any, layer_name: str) -> bool:
    """True for the back copper, False for the front, else raise InvalidLayerError."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    layer = _lookup_board_layer(board, layer_name)
    if layer == BoardLayer.BL_B_Cu:
        return True
    if layer == BoardLayer.BL_F_Cu:
        return False
    raise InvalidLayerError(f"A footprint can only be on F.Cu or B.Cu, not {layer_name}")


def _open_board_path_from_kicad(kicad: Any) -> Optional[str]:
    """Rebuild a PCB path from kipy's project directory and bare board filename."""
    # kipy requires an explicit document type. A no-argument call raises TypeError.
    from kipy.proto.common.types import DocumentType

    for doc in kicad.get_open_documents(DocumentType.DOCTYPE_PCB):
        name = str(getattr(doc, "board_filename", "") or "")
        if name.endswith(".kicad_pcb"):
            root = str(getattr(getattr(doc, "project", None), "path", "") or "")
            return os.path.join(root, name) if root else name
    return None


def find_components(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """Search one live footprint collection without per-item geometry requests."""
    patterns = {key: params.get(key, "").lower() for key in ("reference", "value", "footprint")}
    if not any(patterns.values()):
        return {
            "success": False,
            "message": "Missing search criteria",
            "errorDetails": "At least one of reference, value, or footprint pattern is required",
        }
    matches = []
    layers: Dict[int, str] = {}
    lookup = getattr(board, "get_layer_name", ipc_layer_name)
    for fp in board.get_footprints():
        definition = fp.definition
        link = getattr(definition, "library_link", None) or getattr(definition, "id", "")
        fields = {
            "reference": fp.reference_field.text.value if fp.reference_field else "",
            "value": fp.value_field.text.value if fp.value_field else "",
            "footprint": str(link),
        }
        if not all(pattern in fields[key].lower() for key, pattern in patterns.items()):
            continue
        if fp.layer not in layers:
            layers[fp.layer] = lookup(fp.layer)
        pos = fp.position
        matches.append(
            {
                **fields,
                "position": {"x": pos.x / 1_000_000, "y": pos.y / 1_000_000, "unit": "mm"},
                "rotation": fp.orientation.degrees if fp.orientation else 0,
                "layer": layers[fp.layer],
            }
        )
    return {"success": True, "matchCount": len(matches), "components": matches}


def ipc_layer_name(layer: Any) -> str:
    """Canonical KiCad layer name for an IPC layer value.

    Accepts a protobuf number (``34``), its decimal text (``"34"``), a
    ``BL_B_Cu`` token, or a name that is already canonical.
    """
    if layer is None:
        return ""
    enum_name = getattr(layer, "name", None)
    if isinstance(enum_name, str) and enum_name.startswith("BL_"):
        return enum_name[3:].replace("_", ".")
    text = str(layer).strip()
    if text.startswith("BL_"):
        return text[3:].replace("_", ".")
    try:
        number = int(text)
    except (TypeError, ValueError):
        return text
    return _IPC_LAYER_BY_NUMBER.get(number, text)


def _keepout_polygon_mm(points: List[Dict[str, float]]) -> List[tuple[float, float]]:
    """Validate a simple, non-degenerate polygon before any KiCad mutation."""
    if not isinstance(points, list) or len(points) < 3:
        raise ValueError("A keepout needs at least three polygon vertices")

    vertices = []
    for index, point in enumerate(points):
        if not isinstance(point, dict):
            raise ValueError(f"Vertex {index} must contain numeric x and y")
        x, y = point.get("x"), point.get("y")
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, (int, float))
            or not isinstance(y, (int, float))
            or not math.isfinite(x)
            or not math.isfinite(y)
        ):
            raise ValueError(f"Vertex {index} must contain finite numeric x and y")
        vertices.append((float(x), float(y)))

    from utils.geometry import validate_polygon

    validate_polygon(vertices, "Keepout")
    return vertices


def _same_keepout_outline(
    observed: List[tuple[float, float]], requested: List[tuple[float, float]]
) -> bool:
    """Match the same polygon regardless of its first vertex or winding."""
    if len(observed) != len(requested):
        return False
    count = len(requested)
    for order in (requested, list(reversed(requested))):
        for offset in range(count):
            if all(
                abs(actual_axis - expected_axis) < 1e-6
                for index, actual in enumerate(observed)
                for actual_axis, expected_axis in zip(actual, order[(index + offset) % count])
            ):
                return True
    return False


def _same_angle(a_deg: float, b_deg: float, tol: float = 1e-6) -> bool:
    """True when two angles in degrees name the same orientation (mod 360)."""
    delta = (a_deg - b_deg) % 360.0
    return min(delta, 360.0 - delta) < tol


def _set_orientation_keep_models(fp: Any, angle: Any) -> None:
    """Set a FootprintInstance's orientation without losing its 3D models.

    kipy's ``FootprintInstance.orientation`` setter (kicad-python 0.7.1 and
    0.8.0) rotates the footprint's fields, pads, text, zones and shapes, then
    rebuilds ``definition.items`` from only those types, so every
    ``Footprint3DModel`` is dropped — even when the angle is unchanged. Pushing
    that instance with ``update_items`` then strips the models from the live
    board. Models carry no board-space geometry of their own, so re-attaching
    them unrotated is exact.

    Text boxes, dimensions and barcodes inside the footprint are dropped by the
    same rebuild and cannot be restored this way (they would need rotating), so
    an unchanged orientation is left alone rather than assigned. Upstream fixed
    the setter in kicad-python ca8af42f (unreleased as of 2026-09-23).
    """
    if _same_angle(fp.orientation.degrees, angle.degrees):
        return
    models = list(fp.definition.models)
    fp.orientation = angle
    if not models:
        return
    defn = fp.definition
    present = {m.filename for m in defn.models}
    for model in models:
        if model.filename not in present:
            defn.add_item(model)


# KiCad's IPC ``UpdateItems`` rebuilds a footprint from the message the client
# sends, and that message does not carry everything the footprint holds (#569):
# - the ``(units ...)`` pad-to-unit map, kicad#25859, fixed in KiCad 10.0.8;
# - pad fabrication properties such as a heatsink pad (the ``Pad`` message has no
#   field for them) and the graphic stroke type ``default``, which comes back as
#   ``solid``, kicad#26112, open as of 2026-11-21.
# The loss is inside KiCad, so the server cannot restore it; it can only say so.
_UNITS_MAP_FIXED_IN = (10, 0, 8)
_MAX_LISTED_REFERENCES = 10


def footprint_update_loss_warning(
    version: Optional[Tuple[int, int, int]], references: List[str]
) -> Optional[str]:
    """Warning for a reply whose IPC request rewrote these footprints (#569).

    ``version`` is the running KiCad's (major, minor, patch), or None when it is
    unknown; the ``(units ...)`` loss is mentioned only for KiCad 10 before
    10.0.8, or when the version is unknown.
    """
    if not references:
        return None
    listed = ", ".join(references[:_MAX_LISTED_REFERENCES])
    if len(references) > _MAX_LISTED_REFERENCES:
        listed += f" and {len(references) - _MAX_LISTED_REFERENCES} more"
    lost = []
    if version is None:
        lost.append(
            "on KiCad 10 before 10.0.8, the (units ...) pad-to-unit map (KiCad issue 25859)"
        )
    elif (10, 0, 0) <= version < _UNITS_MAP_FIXED_IN:
        lost.append("the (units ...) pad-to-unit map (KiCad issue 25859, fixed in 10.0.8)")
    lost.append(
        "pad fabrication properties such as a heatsink pad, and the graphic stroke "
        "type 'default', which becomes 'solid' (KiCad issue 26112)"
    )
    return (
        f"KiCad rewrote these footprints over IPC and can drop data from them: {listed}. "
        f"Reported losses: {'; '.join(lost)}. The loss reaches the board file on the "
        "next save, by this server or in KiCad. Check these footprints before saving, "
        "or make this change with the board closed in KiCad, so the file backend "
        "edits it and keeps everything."
    )


class IPCBackend(KiCADBackend):
    """
    KiCAD IPC API backend for real-time UI synchronization.

    Communicates with KiCAD via Protocol Buffers over UNIX sockets.
    Requires KiCAD 9.0+ to be running with IPC enabled.

    Changes made through this backend appear immediately in the KiCAD UI
    without requiring manual reload.
    """

    def __init__(self) -> None:
        self._kicad = None
        self._connected = False
        self._version: Optional[str] = None
        self._kicad_version: Optional[Tuple[int, int, int]] = None
        self._on_change_callbacks: List[Callable] = []

    def connect(self, socket_path: Optional[str] = None) -> bool:
        """
        Connect to running KiCAD instance via IPC.

        Args:
            socket_path: IPC address such as ipc:///tmp/kicad/api.sock. Defaults to
                        KICAD_API_SOCKET, then auto-detection if neither is set.

        Returns:
            True if connection successful

        Raises:
            ConnectionError: If connection fails
        """
        try:
            # Import here to allow module to load even without kicad-python
            from kipy import KiCad

            logger.info("Connecting to KiCAD via IPC...")

            # A default socket may belong to a different open board.
            selected_socket = socket_path or os.environ.get("KICAD_API_SOCKET")
            socket_paths_to_try = []
            if selected_socket:
                socket_paths_to_try.append(selected_socket)
            else:
                # Common socket locations (Unix-like systems only)
                # Windows uses named pipes, handled by auto-detect
                if platform.system() != "Windows":
                    socket_paths_to_try.append("ipc:///tmp/kicad/api.sock")  # Linux default
                    # XDG runtime directory (requires getuid, Unix only)
                    if hasattr(os, "getuid"):
                        socket_paths_to_try.append(f"ipc:///run/user/{os.getuid()}/kicad/api.sock")

                # Auto-detect for all platforms (Windows uses named pipes, Unix uses sockets)
                socket_paths_to_try.append(None)

            last_error = None
            for path in socket_paths_to_try:
                try:
                    logger.debug(f"Trying socket path: {path or 'auto-detect'}")
                    kicad, elapsed = self._open_with_timeout(KiCad, path, IPC_CONNECT_TIMEOUT_S)
                    self._kicad = kicad
                    self._kicad_version = None
                    logger.info(f"Connected via socket: {path or 'auto-detected'} ({elapsed:.2f}s)")
                    break
                except Exception as e:
                    last_error = e
                    logger.debug(f"Failed to connect via {path or 'auto-detect'}: {e}")
                    continue
            else:
                if selected_socket:
                    source = "socket_path" if socket_path else "KICAD_API_SOCKET"
                    raise ConnectionError(f"{source}={selected_socket!r}: {last_error}")
                raise ConnectionError(f"Could not connect to KiCAD IPC: {last_error}")

            # Get version info
            self._version = self._get_kicad_version()
            logger.info(f"Connected to KiCAD {self._version} via IPC")
            self._connected = True
            return True

        except ImportError as e:
            logger.error("kicad-python library not found")
            raise APINotAvailableError(
                "IPC backend requires kicad-python. " "Install with: pip install kicad-python"
            ) from e
        except Exception as e:
            logger.error(f"Failed to connect via IPC: {e}")
            logger.info(
                "Ensure KiCAD is running with IPC enabled: "
                "Preferences > Plugins > Enable IPC API Server"
            )
            raise ConnectionError(f"IPC connection failed: {e}") from e

    def _open_with_timeout(self, KiCad: Any, path: Optional[str], timeout_s: float):
        """Open one kipy connection and ping it, bounded by a wall-clock timeout.

        kipy's dial uses pynng block_on_dial=True (no timeout), so the open+ping
        can hang if KiCad is busy and not servicing its socket. Run it in a
        daemon thread and give up after ``timeout_s`` — a stuck thread is
        orphaned (harmless: daemon, dies with the process) rather than blocking
        the command loop until the client's ~240s watchdog fires.

        Returns (kicad, elapsed_seconds). Raises TimeoutError on overrun, or the
        underlying exception if the attempt failed fast.
        """
        result: Dict[str, Any] = {}
        start = time.monotonic()

        def worker() -> None:
            try:
                kicad = KiCad(socket_path=path) if path else KiCad()
                kicad.ping()  # returns None on success, raises on failure
                result["kicad"] = kicad
            except Exception as e:  # noqa: BLE001 — surfaced to caller below
                result["error"] = e

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(timeout_s)
        elapsed = time.monotonic() - start

        if t.is_alive():
            raise TimeoutError(
                f"IPC connect exceeded {timeout_s:.1f}s (KiCad busy or not servicing "
                f"its socket); falling back to SWIG"
            )
        if "error" in result:
            raise result["error"]
        return result["kicad"], elapsed

    def _get_kicad_version(self) -> str:
        """Get KiCAD version string."""
        try:
            if self._kicad.check_version():
                return self._kicad.get_api_version()
            return "9.0+ (version mismatch)"
        except Exception:
            return "unknown"

    def disconnect(self) -> None:
        """Disconnect from KiCAD.

        kipy does not expose a public close(), but it holds a persistent pynng
        socket at ``KiCad._client._conn``. Simply dropping the reference orphans
        that socket and leaks its OS file descriptors (they are not released
        promptly by GC), so long-lived sessions that reconnect accumulate fds.
        Close the underlying socket explicitly, tolerating any internal changes.
        """
        if self._kicad:
            try:
                conn = getattr(getattr(self._kicad, "_client", None), "_conn", None)
                if conn is not None and hasattr(conn, "close"):
                    conn.close()
                    logger.debug("Closed underlying KiCAD IPC socket")
            except Exception as e:
                logger.debug(f"Error closing IPC socket during disconnect: {e}")
            self._kicad = None
            self._kicad_version = None
            self._connected = False
            logger.info("Disconnected from KiCAD IPC")

    def is_connected(self) -> bool:
        """Check if connected to KiCAD."""
        if not self._connected or not self._kicad:
            return False
        try:
            # ping() returns None on success, raises on failure
            self._kicad.ping()
            return True
        except Exception:
            self._connected = False
            return False

    def get_version(self) -> str:
        """Get KiCAD version."""
        return self._version or "unknown"

    def running_kicad_version(self) -> Optional[Tuple[int, int, int]]:
        """(major, minor, patch) of the KiCad this backend is connected to.

        ``get_version`` reports the API version kicad-python was built against,
        which is not the running KiCad. This asks KiCad itself, and caches the
        answer for the connection. None when it cannot be read.
        """
        if self._kicad_version is None and self._kicad is not None:
            try:
                v = self._kicad.get_version()
                self._kicad_version = (int(v.major), int(v.minor), int(v.patch))
            except Exception as e:
                logger.debug(f"Could not read the running KiCad version: {e}")
        return self._kicad_version

    def get_open_board_path(self) -> Optional[str]:
        """Path of the .kicad_pcb currently open in the live KiCad GUI, if any.

        Used to decide whether the GUI session and the MCP's loaded board refer
        to the same file before routing commands over IPC (issue #223).
        """
        if not self.is_connected():
            return None
        try:
            return _open_board_path_from_kicad(self._kicad)
        except Exception as e:
            logger.debug(f"Could not read open documents via IPC: {e}")
        return None

    def get_open_schematics(self) -> List[Dict[str, str]]:
        """Root schematics open in the live KiCad GUI.

        Each entry has the root sheet's file name and, when KiCad reports the
        project, its full path ("" otherwise). KiCad 10's IPC API can list open
        schematics but cannot edit, save or reload them, and KiCad 10.0.7
        leaves the project path empty for schematics. KiCad 11.0.0-rc1 leaves
        the file name empty and reports the project's name and path instead.
        """
        if not self.is_connected():
            return []
        try:
            from kipy.proto.common.types import DocumentType

            schematics = []
            for doc in self._kicad.get_open_documents(DocumentType.DOCTYPE_SCHEMATIC):
                project = getattr(doc, "project", None)
                name = str(getattr(doc, "board_filename", "") or "")
                project_name = str(getattr(project, "name", "") or "")
                if not name and project_name:
                    # The root sheet is named after the project.
                    name = f"{project_name}.kicad_sch"
                if not name.endswith(".kicad_sch"):
                    continue
                root = str(getattr(project, "path", "") or "")
                schematics.append(
                    {
                        "name": os.path.basename(name),
                        "path": os.path.join(root, name) if root else "",
                    }
                )
            return schematics
        except Exception as e:
            logger.debug(f"Could not read open schematics via IPC: {e}")
        return []

    def register_change_callback(self, callback: Callable) -> None:
        """Register a callback to be called when changes are made."""
        self._on_change_callbacks.append(callback)

    def _notify_change(self, change_type: str, details: Dict[str, Any]) -> None:
        """Notify registered callbacks of a change."""
        for callback in self._on_change_callbacks:
            try:
                callback(change_type, details)
            except Exception as e:
                logger.warning(f"Change callback error: {e}")

    # Project Operations
    def create_project(self, path: Path, name: str) -> Dict[str, Any]:
        """
        Create a new KiCAD project.

        Note: The IPC API doesn't directly create projects.
        Projects must be created through the UI or file system.
        """
        if not self.is_connected():
            raise ConnectionError("Not connected to KiCAD")

        # IPC API doesn't have project creation - use file-based approach
        logger.warning("Project creation via IPC not fully supported - using hybrid approach")

        # For now, we'll return info about what needs to happen
        return {
            "success": False,
            "message": "Direct project creation not supported via IPC",
            "suggestion": "Open KiCAD and create a new project, or use SWIG backend",
        }

    def open_project(self, path: Path) -> Dict[str, Any]:
        """Open existing project via IPC."""
        if not self.is_connected():
            raise ConnectionError("Not connected to KiCAD")

        try:
            # Check for open documents
            documents = self._kicad.get_open_documents()

            # Look for matching project
            path_str = str(path)
            for doc in documents:
                if path_str in str(doc):
                    return {
                        "success": True,
                        "message": f"Project already open: {path}",
                        "path": str(path),
                    }

            return {
                "success": False,
                "message": "Project not currently open in KiCAD",
                "suggestion": "Open the project in KiCAD first, then connect via IPC",
            }

        except Exception as e:
            logger.error(f"Failed to check project: {e}")
            return {"success": False, "message": "Failed to check project", "errorDetails": str(e)}

    def save_project(self, path: Optional[Path] = None, overwrite: bool = False) -> Dict[str, Any]:
        """Save current project via IPC."""
        if not self.is_connected():
            raise ConnectionError("Not connected to KiCAD")

        try:
            board = self._kicad.get_board()
            if path:
                saved = board.save_as(str(path), overwrite=overwrite)
            else:
                saved = board.save()

            if saved is False:
                return {
                    "success": False,
                    "message": "Failed to save project",
                    "errorDetails": "KiCad IPC save returned false",
                }

            self._notify_change("save", {"path": str(path) if path else "current"})

            return {"success": True, "message": "Project saved successfully"}
        except Exception as e:
            logger.error(f"Failed to save project: {e}")
            return {"success": False, "message": "Failed to save project", "errorDetails": str(e)}

    def close_project(self) -> None:
        """Close current project (not supported via IPC)."""
        logger.warning("Closing projects via IPC is not supported")

    # Board Operations
    def get_board(self) -> "IPCBoardAPI":
        """Get board API for real-time manipulation."""
        if not self.is_connected():
            raise ConnectionError("Not connected to KiCAD")

        return IPCBoardAPI(self._kicad, self._notify_change)


def _check_text_rotation(board, uid: str, rotation: float) -> None:
    # Some nightlies echo the requested angle over IPC but serialize it as zero.
    import sexpdata
    from utils.ipc_snapshot import board_as_string
    from utils.sexpr_format import match_paren

    # Avoid constructing a Python tree for the whole board just to read one label.
    data = board_as_string(board)
    # Searching is much faster than walking a large board one character at a time.
    start = -1
    while (start := data.find("(gr_text ", start + 1)) != -1:
        end = match_paren(data, start)
        if end == -1:
            continue
        if data.find(uid, start, end) == -1:
            continue
        item = sexpdata.loads(data[start : end + 1])
        fields = {str(v[0]): v[1:] for v in item if isinstance(v, list)}
        if fields.get("uuid") == [uid]:
            at = fields["at"]
            angle = at[2] if len(at) == 3 else 0
            # KiCad writes ten significant digits.
            if abs(math.remainder(angle - rotation, 360)) > 1e-6:
                raise ValueError(f"KiCad serialized text rotation as {angle} instead of {rotation}")
            return
    raise RuntimeError("Cannot verify text rotation in the serialized board")


class IPCBoardAPI(BoardAPI):
    """
    Board API implementation for IPC backend.

    All changes made through this API appear immediately in the KiCAD UI.
    Uses transactions for proper undo/redo support.
    """

    def __init__(self, kicad_instance: Any, notify_callback: Callable) -> None:
        self._kicad = kicad_instance
        self._board = None
        self._notify = notify_callback
        self._current_commit = None

    def get_open_board_path(self) -> Optional[str]:
        """Full path of the PCB document reported by this live IPC connection."""
        return _open_board_path_from_kicad(self._kicad)

    def _get_board(self) -> Any:
        """Get board instance, connecting if needed."""
        if self._board is None:
            try:
                self._board = self._kicad.get_board()
            except Exception as e:
                logger.error(f"Failed to get board: {e}")
                raise ConnectionError(f"No board open in KiCAD: {e}")
        return self._board

    def begin_transaction(self, description: str = "MCP Operation") -> None:
        """Begin a transaction for grouping operations into a single undo step."""
        board = self._get_board()
        self._current_commit = board.begin_commit()
        logger.debug(f"Started transaction: {description}")

    def commit_transaction(self, description: str = "MCP Operation") -> None:
        """Commit the current transaction."""
        if self._current_commit:
            board = self._get_board()
            board.push_commit(self._current_commit, description)
            self._current_commit = None
            logger.debug(f"Committed transaction: {description}")

    def rollback_transaction(self) -> None:
        """Roll back the current transaction."""
        if self._current_commit:
            board = self._get_board()
            board.drop_commit(self._current_commit)
            self._current_commit = None
            logger.debug("Rolled back transaction")

    def save(self) -> bool:
        """Save the board immediately."""
        try:
            board = self._get_board()
            board.save()
            self._notify("save", {})
            return True
        except Exception as e:
            logger.error(f"Failed to save board: {e}")
            return False

    def set_size(self, width: float, height: float, unit: str = "mm") -> bool:
        """
        Set board size.

        Note: Board size in KiCAD is typically defined by the board outline,
        not a direct size property. This method may need to create/modify
        the board outline.
        """
        try:
            from kipy.board_types import BoardRectangle
            from kipy.geometry import Vector2
            from kipy.proto.board.board_types_pb2 import BoardLayer
            from kipy.util.units import from_mm

            board = self._get_board()

            # Convert to nm
            if unit == "mm":
                w = from_mm(width)
                h = from_mm(height)
            else:
                w = int(width * INCH_TO_NM)
                h = int(height * INCH_TO_NM)

            # Create board outline rectangle on Edge.Cuts layer
            rect = BoardRectangle()
            rect.start = Vector2.from_xy(0, 0)
            rect.end = Vector2.from_xy(w, h)
            rect.layer = BoardLayer.BL_Edge_Cuts
            rect.width = from_mm(0.1)  # Standard edge cut width

            # Begin transaction for undo support
            commit = board.begin_commit()
            board.create_items(rect)
            board.push_commit(commit, f"Set board size to {width}x{height} {unit}")

            self._notify("board_size", {"width": width, "height": height, "unit": unit})

            return True

        except Exception as e:
            logger.error(f"Failed to set board size: {e}")
            return False

    def get_extents(self, unit: str = "mm") -> Dict[str, Any]:
        """Use KiCad's stroke-inclusive boxes for Edge.Cuts drawings.

        Like ``BOARD::GetBoardEdgesBoundingBox``, this includes Edge.Cuts shapes
        drawn inside footprints (edge connectors, board-shape footprints).
        """
        scale = {"mm": 1000000, "mil": 25400, "inch": 25400000}.get(unit)
        if not scale:
            raise ValueError(f"Unsupported unit: {unit}")
        board = self._get_board()
        shapes = list(board.get_shapes())
        for footprint in board.get_footprints():
            shapes.extend(footprint.definition.shapes)
        boxes = [
            self._get_box2_extents(board.get_item_bounding_box(shape))
            for shape in shapes
            if ipc_layer_name(shape.layer) == "Edge.Cuts"
        ]
        left = min((b[0] for b in boxes), default=0)
        top = min((b[1] for b in boxes), default=0)
        right = max((b[2] for b in boxes), default=0)
        bottom = max((b[3] for b in boxes), default=0)
        return {
            "left": left / scale,
            "top": top / scale,
            "right": right / scale,
            "bottom": bottom / scale,
            "width": (right - left) / scale,
            "height": (bottom - top) / scale,
            "center": {
                "x": (left + (right - left) // 2) / scale,
                "y": (top + (bottom - top) // 2) / scale,
            },
            "unit": unit,
        }

    def get_size(self) -> Dict[str, Any]:
        """Get current board size from bounding box."""
        try:
            bounds = self.get_extents()
            return {key: bounds[key] for key in ("width", "height", "unit")}
        except Exception as e:
            logger.error(f"Failed to get board size: {e}")
            return {
                "width": 0,
                "height": 0,
                "unit": "mm",
                "error": str(e),
                "_geometry_error": not isinstance(e, ConnectionError),
            }

    @staticmethod
    def _get_box2_extents(bbox: Any) -> tuple[float, float, float, float]:
        """Return left/top/right/bottom for kipy Box2 wrappers across versions."""
        if hasattr(bbox, "min") and hasattr(bbox, "max"):
            return bbox.min.x, bbox.min.y, bbox.max.x, bbox.max.y

        if hasattr(bbox, "pos") and hasattr(bbox, "size"):
            x1 = bbox.pos.x
            y1 = bbox.pos.y
            x2 = x1 + bbox.size.x
            y2 = y1 + bbox.size.y
            return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)

        raise AttributeError("Unsupported Box2 shape: expected min/max or pos/size")

    def add_layer(self, layer_name: str, layer_type: str) -> bool:
        """Add layer to the board (layers are typically predefined in KiCAD)."""
        logger.warning("Layer management via IPC is limited - layers are predefined")
        return False

    def get_enabled_layers(self) -> List[str]:
        """Return user-visible names in board order. Propagate incomplete reads."""
        board = self._get_board()
        layers = board.get_enabled_layers()
        if not hasattr(board, "get_layer_name"):
            # kicad-python 0.5 only exposes canonical layer tokens.
            from kipy.proto.board.board_types_pb2 import BoardLayer

            return [ipc_layer_name(BoardLayer.Name(layer)) for layer in layers]
        return [board.get_layer_name(layer) for layer in layers]

    def set_active_layer(self, layer_name: str) -> Dict[str, Any]:
        """Make a layer the PCB editor's active layer.

        The active layer is editor state, so this only exists on a live board.
        """
        from kipy.proto.board.board_types_pb2 import BoardLayer

        board = self._get_board()
        try:
            # Also resolves user-defined layer names (KiCad 10.0.6+).
            layer = board.get_layer_by_name(layer_name)
        except Exception:
            # kipy enum names follow KiCad's canonical names (In3.Cu -> BL_In3_Cu).
            enum_name = "BL_" + layer_name.replace(".", "_")
            layer = (
                BoardLayer.Value(enum_name)
                if enum_name in BoardLayer.keys()
                else BoardLayer.BL_UNDEFINED
            )
        if layer == BoardLayer.BL_UNDEFINED:
            return {
                "success": False,
                "message": "Layer not found",
                "errorDetails": f"Layer '{layer_name}' does not exist",
            }
        if layer not in board.get_enabled_layers():
            return {
                "success": False,
                "message": "Layer not found",
                "errorDetails": f"Layer '{layer_name}' is not enabled on this board",
            }
        board.set_active_layer(layer)
        return {
            "success": True,
            "message": f"Set active layer to: {layer_name}",
            "layer": {"name": layer_name, "id": int(board.get_active_layer())},
        }

    def list_components(self, *, include_pads: bool = False) -> List[Dict[str, Any]]:
        """List all components (footprints) on the board."""
        try:
            from kipy.util.units import to_mm

            board = self._get_board()
            footprints = board.get_footprints()

            components = []
            for fp in footprints:
                try:
                    pos = fp.position

                    # Try to get bounding box
                    bbox_data = None
                    try:
                        bbox = board.get_item_bounding_box(fp)
                        if bbox:
                            bbox_data = {
                                "min_x": to_mm(bbox.min.x),
                                "min_y": to_mm(bbox.min.y),
                                "max_x": to_mm(bbox.max.x),
                                "max_y": to_mm(bbox.max.y),
                                "width": to_mm(bbox.max.x - bbox.min.x),
                                "height": to_mm(bbox.max.y - bbox.min.y),
                                "unit": "mm",
                            }
                    except Exception:
                        pass  # Bounding box may not be available via IPC

                    # Fallback: compute bounding box from pad positions + sizes
                    if not bbox_data:
                        try:
                            pads = fp.pads if hasattr(fp, "pads") else []
                            pad_list = list(pads)
                            if pad_list:
                                min_x = float("inf")
                                min_y = float("inf")
                                max_x = float("-inf")
                                max_y = float("-inf")
                                for pad in pad_list:
                                    px = to_mm(pad.position.x) if pad.position else 0
                                    py = to_mm(pad.position.y) if pad.position else 0
                                    pw = (
                                        to_mm(pad.size.x) / 2
                                        if hasattr(pad, "size") and pad.size
                                        else 0.5
                                    )
                                    ph = (
                                        to_mm(pad.size.y) / 2
                                        if hasattr(pad, "size") and pad.size
                                        else 0.5
                                    )
                                    min_x = min(min_x, px - pw)
                                    min_y = min(min_y, py - ph)
                                    max_x = max(max_x, px + pw)
                                    max_y = max(max_y, py + ph)
                                margin = 0.25  # mm — small margin for component body beyond pads
                                bbox_data = {
                                    "min_x": min_x - margin,
                                    "min_y": min_y - margin,
                                    "max_x": max_x + margin,
                                    "max_y": max_y + margin,
                                    "width": (max_x - min_x) + 2 * margin,
                                    "height": (max_y - min_y) + 2 * margin,
                                    "unit": "mm",
                                }
                        except Exception as e:
                            logger.debug(f"Could not compute bbox from pads: {e}")

                    components.append(
                        {
                            "reference": (
                                fp.reference_field.text.value if fp.reference_field else ""
                            ),
                            "value": fp.value_field.text.value if fp.value_field else "",
                            "footprint": (
                                str(fp.definition.library_link)
                                if fp.definition and hasattr(fp.definition, "library_link")
                                else (
                                    str(fp.definition.id)
                                    if fp.definition and hasattr(fp.definition, "id")
                                    else ""
                                )
                            ),
                            "position": {
                                "x": to_mm(pos.x) if pos else 0,
                                "y": to_mm(pos.y) if pos else 0,
                                "unit": "mm",
                            },
                            "rotation": fp.orientation.degrees if fp.orientation else 0,
                            "layer": ipc_layer_name(fp.layer) if hasattr(fp, "layer") else "F.Cu",
                            "id": fp.id.value if hasattr(fp, "id") else "",
                            "boundingBox": bbox_data,
                        }
                    )
                    if include_pads:
                        # kipy stores pad centres in absolute board coordinates.
                        components[-1]["pads"] = [
                            {
                                "number": pad.number,
                                "net": pad.net.name,
                                "x": to_mm(pad.position.x),
                                "y": to_mm(pad.position.y),
                            }
                            for pad in fp.definition.pads
                        ]
                except Exception as e:
                    if include_pads:
                        raise
                    logger.warning(f"Error processing footprint: {e}")
                    continue

            return components

        except Exception as e:
            if include_pads:
                raise
            logger.error(f"Failed to list components: {e}")
            return []

    @staticmethod
    def _box_mm(box: Any) -> Optional[Dict[str, Any]]:
        from kipy.util.units import to_mm

        if box is None:
            return None
        pos, size = box.pos, box.size
        return {
            "min_x": to_mm(pos.x),
            "min_y": to_mm(pos.y),
            "max_x": to_mm(pos.x + size.x),
            "max_y": to_mm(pos.y + size.y),
            "width": to_mm(size.x),
            "height": to_mm(size.y),
            "unit": "mm",
        }

    @staticmethod
    def _courtyard_box(fp: Any) -> Any:
        """Approximate KiCad's cached courtyard bounds from live drawings."""
        from collections import Counter

        try:
            from kipy.board_types import BoardLayer, BoardShape, to_concrete_board_shape
            from kipy.util.units import from_mm

            items = fp.definition.items
            for layer in (BoardLayer.BL_F_CrtYd, BoardLayer.BL_B_CrtYd):
                result = None
                widths: Counter = Counter()
                for item in items:
                    if not isinstance(item, BoardShape) or item.layer != layer:
                        continue
                    widths[item.attributes.stroke.width] += 1
                    shape: Any = to_concrete_board_shape(item)
                    if shape is None:
                        return None
                    box = shape.bounding_box()
                    if result is None:
                        result = box
                    else:
                        result.merge(box)
                if result is not None:
                    # FOOTPRINT::BuildCourtyardCaches shrinks the polygon by 5 um
                    # and sets the dominant line width. Box2.inflate grows the
                    # total size, not each side. IPC does not expose the polygon.
                    width = widths.most_common(1)[0][0] or from_mm(0.05)
                    result.inflate(2 * (width - from_mm(0.005)))
                    return result
        except (ImportError, AttributeError, NotImplementedError, ValueError) as exc:
            logger.debug("Courtyard geometry unavailable: %s", exc)
        return None

    def get_component_properties(self, reference: str) -> Optional[Dict[str, Any]]:
        """Read geometry only for the requested live footprint."""
        from kipy.util.units import to_mm

        board = self._get_board()
        for fp in board.get_footprints():
            if not fp.reference_field or fp.reference_field.text.value != reference:
                continue
            definition = fp.definition
            link = getattr(definition, "library_link", None) or getattr(definition, "id", "")
            bbox = board.get_item_bounding_box(fp, include_text=True)
            courtyard = self._courtyard_box(fp)
            return {
                "reference": reference,
                "value": fp.value_field.text.value if fp.value_field else "",
                "footprint": str(link),
                "position": {"x": to_mm(fp.position.x), "y": to_mm(fp.position.y), "unit": "mm"},
                "rotation": fp.orientation.degrees if fp.orientation else 0,
                "layer": ipc_layer_name(fp.layer),
                "id": fp.id.value,
                "boundingBox": self._box_mm(bbox),
                "courtyard": self._box_mm(courtyard),
                "courtyardApproximate": courtyard is not None,
            }
        return None

    def get_component_pads(self, reference: str) -> Optional[Dict[str, Any]]:
        """Pads of one footprint on the live board, with its position and layer (#597).

        Pad fields match the SWIG get_component_pads reply. Returns None when
        no footprint has ``reference``.
        """
        from kipy.proto.board.board_types_pb2 import PadStackShape, PadType
        from kipy.util.units import to_mm

        board = self._get_board()
        footprint = None
        for fp in board.get_footprints():
            if fp.reference_field and fp.reference_field.text.value == reference:
                footprint = fp
                break
        if footprint is None:
            return None

        shapes = {
            PadStackShape.PSS_CIRCLE: "circle",
            PadStackShape.PSS_RECTANGLE: "rect",
            PadStackShape.PSS_OVAL: "oval",
            PadStackShape.PSS_TRAPEZOID: "trapezoid",
            PadStackShape.PSS_ROUNDRECT: "roundrect",
            PadStackShape.PSS_CHAMFEREDRECT: "chamfered_rect",
            PadStackShape.PSS_CUSTOM: "custom",
        }
        types = {
            PadType.PT_PTH: "through_hole",
            PadType.PT_SMD: "smd",
            PadType.PT_EDGE_CONNECTOR: "connector",
            PadType.PT_NPTH: "npth",
        }
        pads = []
        for pad in footprint.definition.pads:
            copper = pad.padstack.copper_layers
            first = copper[0] if copper else None
            drill = pad.padstack.drill.diameter.x
            net = pad.net.proto
            pads.append(
                {
                    "name": pad.number,
                    "number": pad.number,
                    "position": {
                        "x": to_mm(pad.position.x),
                        "y": to_mm(pad.position.y),
                        "unit": "mm",
                    },
                    "net": net.name,
                    # KiCad 10 deprecates net codes in the API; None when not sent.
                    "netCode": net.code.value if net.HasField("code") else None,
                    "shape": shapes.get(first.shape, "unknown") if first else "unknown",
                    "type": types.get(pad.pad_type, "unknown"),
                    "size": (
                        {"x": to_mm(first.size.x), "y": to_mm(first.size.y), "unit": "mm"}
                        if first
                        else None
                    ),
                    "drillSize": to_mm(drill) if drill > 0 else None,
                }
            )

        position = footprint.position
        return {
            "componentPosition": {"x": to_mm(position.x), "y": to_mm(position.y), "unit": "mm"},
            "layer": ipc_layer_name(footprint.layer),
            "pads": pads,
        }

    def place_component(
        self,
        reference: str,
        footprint: str,
        x: float,
        y: float,
        rotation: float = 0,
        layer: str = "F.Cu",
        value: str = "",
    ) -> bool:
        """
        Place a component on the board.

        The component appears immediately in the KiCAD UI.

        This method uses a hybrid approach:
        1. Load the footprint definition from the library using pcbnew (SWIG)
        2. Place it on the board via IPC for real-time UI updates

        Args:
            reference: Component reference designator (e.g., "R1", "U1")
            footprint: Footprint path in format "Library:FootprintName" or just "FootprintName"
            x: X position in mm
            y: Y position in mm
            rotation: Rotation angle in degrees
            layer: "F.Cu" or "B.Cu", or the board's own name for either
            value: Component value (optional)

        Raises InvalidLayerError, before anything is placed, for any other layer.
        """
        # The board may have renamed its copper layers, so resolve the side
        # first and hand the canonical name to the placement helpers.
        layer = "B.Cu" if _footprint_side_is_back(self._get_board(), layer) else "F.Cu"
        try:
            # First, try to load the footprint from library using pcbnew SWIG
            loaded_fp = self._load_footprint_from_library(footprint)

            if loaded_fp:
                # We have the footprint from the library - place it via SWIG
                # then sync to IPC for UI update
                return self._place_loaded_footprint(
                    loaded_fp, reference, x, y, rotation, layer, value
                )
            else:
                # Fallback: Create a basic placeholder footprint via IPC
                logger.warning(
                    f"Could not load footprint '{footprint}' from library, creating placeholder"
                )
                return self._place_placeholder_footprint(
                    reference, footprint, x, y, rotation, layer, value
                )

        except Exception as e:
            logger.error(f"Failed to place component: {e}")
            return False

    def _board_file_path(self) -> Optional[str]:
        """Absolute path of the board this API is bound to, or None.

        Read from kipy's own document specifier for that board (project
        directory plus board file name), so it names the board the commit will
        go to rather than whichever PCB document is listed first.
        """
        try:
            board = self._get_board()
            name = str(getattr(board, "name", "") or "")
            root = str(getattr(board.get_project(), "path", "") or "")
        except Exception as e:
            logger.debug(f"Could not read the bound board's path over IPC: {e}")
            return None
        if not name:
            return None
        return os.path.join(root, name) if root else name

    def _load_footprint_from_library(self, footprint_path: str) -> Any:
        """
        Load a footprint from the library using pcbnew SWIG API.

        The library is resolved through the same fp-lib-table parsing the SWIG
        path uses (``commands.library.LibraryManager``: the global table plus the
        bound project's own table), then loaded with ``FootprintLoad(path, name)``.
        The previous lookup went through ``pcbnew.GetGlobalFootprintLib()``, which
        KiCad 10 removed, so every call raised AttributeError and place_component
        quietly fell back to a placeholder footprint (#378).

        Args:
            footprint_path: Either "Library:FootprintName" or just "FootprintName"

        Returns:
            pcbnew.FOOTPRINT object or None if not found
        """
        try:
            import pcbnew
            from commands.library import LibraryManager
        except ImportError:
            logger.warning("pcbnew not available - cannot load footprints from library")
            return None

        try:
            board_path = self._board_file_path()
            project_dir = Path(board_path).parent if board_path else None
            found = LibraryManager(project_dir).find_footprint(footprint_path)
            if not found:
                logger.warning(f"Footprint '{footprint_path}' not found in any library")
                return None
            library_path, fp_name = found
            loaded_fp = pcbnew.FootprintLoad(library_path, fp_name)
            if not loaded_fp:
                logger.warning(f"FootprintLoad returned nothing for '{fp_name}' in {library_path}")
                return None
            logger.info(f"Loaded footprint '{fp_name}' from {library_path}")
            return loaded_fp
        except Exception as e:
            logger.error(f"Error loading footprint from library: {e}")
            return None

    def _place_loaded_footprint(
        self,
        loaded_fp: Any,
        reference: str,
        x: float,
        y: float,
        rotation: float,
        layer: str,
        value: str,
    ) -> bool:
        """
        Place a loaded pcbnew footprint onto the board.

        Uses SWIG to add the footprint, then notifies for IPC sync.
        """
        try:
            import pcbnew

            board = self._get_board()

            # The board file behind the live document. This used to call
            # get_open_documents() without a document type, which kipy rejects
            # with a TypeError, so the path was never found and placement fell
            # through to pcbnew.GetBoard() -- None outside KiCad's own process --
            # and from there to a placeholder footprint (#378).
            board_path = self._board_file_path()

            if board_path and os.path.exists(board_path):
                # Load board via pcbnew
                pcb_board = pcbnew.LoadBoard(board_path)
            else:
                # Try to get from pcbnew directly
                pcb_board = pcbnew.GetBoard()

            if not pcb_board:
                logger.error("Could not get pcbnew board instance")
                return self._place_placeholder_footprint(
                    reference, "", x, y, rotation, layer, value
                )

            # Set footprint position and properties
            scale = MM_TO_NM
            loaded_fp.SetPosition(pcbnew.VECTOR2I(int(x * scale), int(y * scale)))
            loaded_fp.SetOrientationDegrees(rotation)

            # Set reference if provided; otherwise keep the library's own
            if reference:
                loaded_fp.SetReference(reference)

            # Set value if provided
            if value:
                loaded_fp.SetValue(value)

            # Set layer (flip if bottom)
            if layer == "B.Cu":
                if not loaded_fp.IsFlipped():
                    loaded_fp.Flip(loaded_fp.GetPosition(), False)

            # Add to board
            pcb_board.Add(loaded_fp)

            # Save the board so IPC can see the changes
            with preserve_project_settings(board_path):
                pcbnew.SaveBoard(board_path, pcb_board)

            # Refresh IPC view
            try:
                board.revert()  # Reload from disk to sync IPC
            except Exception as e:
                logger.debug(f"Could not refresh IPC board: {e}")

            self._notify(
                "component_placed",
                {
                    "reference": reference,
                    "footprint": loaded_fp.GetFPIDAsString(),
                    "position": {"x": x, "y": y},
                    "rotation": rotation,
                    "layer": layer,
                    "loaded_from_library": True,
                },
            )

            logger.info(
                f"Placed component {reference} ({loaded_fp.GetFPIDAsString()}) at ({x}, {y}) mm"
            )
            return True

        except Exception as e:
            logger.error(f"Error placing loaded footprint: {e}")
            # Fall back to placeholder
            return self._place_placeholder_footprint(reference, "", x, y, rotation, layer, value)

    def _place_placeholder_footprint(
        self,
        reference: str,
        footprint: str,
        x: float,
        y: float,
        rotation: float,
        layer: str,
        value: str,
    ) -> bool:
        """
        Place a placeholder footprint when library loading fails.

        Creates a basic footprint via IPC with just reference/value fields.
        """
        try:
            from kipy.board_types import FootprintInstance
            from kipy.geometry import Angle, Vector2
            from kipy.proto.board.board_types_pb2 import BoardLayer
            from kipy.util.units import from_mm

            board = self._get_board()

            # A footprint on a board is a FootprintInstance; kipy's Footprint is the
            # library definition and has no reference or value field, so this
            # path always failed with AttributeError.
            fp = FootprintInstance()
            fp.position = Vector2.from_xy(from_mm(x), from_mm(y))
            fp.orientation = Angle.from_degrees(rotation)

            # Set layer
            if layer == "B.Cu":
                fp.layer = BoardLayer.BL_B_Cu
            else:
                fp.layer = BoardLayer.BL_F_Cu

            # Set reference and value
            if fp.reference_field:
                fp.reference_field.text.value = reference
            if fp.value_field:
                fp.value_field.text.value = value if value else footprint

            # Begin transaction
            commit = board.begin_commit()
            board.create_items(fp)
            board.push_commit(commit, f"Placed component {reference}")

            self._notify(
                "component_placed",
                {
                    "reference": reference,
                    "footprint": footprint,
                    "position": {"x": x, "y": y},
                    "rotation": rotation,
                    "layer": layer,
                    "loaded_from_library": False,
                    "is_placeholder": True,
                },
            )

            logger.info(f"Placed placeholder component {reference} at ({x}, {y}) mm")
            return True

        except Exception as e:
            logger.error(f"Failed to place placeholder component: {e}")
            return False

    def move_component(
        self,
        reference: str,
        x: float,
        y: float,
        rotation: Optional[float] = None,
        layer: Optional[str] = None,
    ) -> bool:
        """Move a component to a new position (updates UI immediately).

        ``layer`` (F.Cu or B.Cu, or the board's own name for either) flips the
        part to that side when it is on the other one, the same as the SWIG
        handler. Raises IPCRequestError for an invalid layer, before anything
        moves, or when KiCad could not flip the part; the move is then undone.
        """
        to_back = _footprint_side_is_back(self._get_board(), layer) if layer else None
        try:
            from kipy.geometry import Angle, Vector2
            from kipy.proto.board.board_types_pb2 import BoardLayer
            from kipy.util.units import from_mm

            board = self._get_board()
            footprints = board.get_footprints()

            # Find the footprint by reference
            target_fp = None
            for fp in footprints:
                if fp.reference_field and fp.reference_field.text.value == reference:
                    target_fp = fp
                    break

            if not target_fp:
                logger.error(f"Component not found: {reference}")
                return False

            needs_flip = to_back is not None and (target_fp.layer == BoardLayer.BL_B_Cu) != to_back
            if needs_flip and not hasattr(board, "flip_items"):
                # kipy older than 0.8.0 has no flip command at all.
                raise IPCRequestError(
                    f"Flipping {reference} to the other side over IPC needs kicad-python "
                    "0.8.0 and KiCad 10.0.6 or later. The part was not moved."
                )
            old_position = Vector2.from_xy(target_fp.position.x, target_fp.position.y)
            old_orientation = Angle.from_degrees(target_fp.orientation.degrees)
            new_position = Vector2.from_xy(from_mm(x), from_mm(y))

            # Update position
            target_fp.position = new_position

            if rotation is not None:
                _set_orientation_keep_models(target_fp, Angle.from_degrees(rotation))

            # Apply changes
            commit = board.begin_commit()
            board.update_items([target_fp])
            board.push_commit(commit, f"Moved component {reference}")

            if needs_flip:
                # As on the SWIG path: set position and rotation, then flip, so
                # KiCad mirrors the rotation (45 becomes 135). flip_items needs
                # KiCad 10.0.6+; if KiCad could not flip the part, undo the move.
                try:
                    flipped = board.flip_items(target_fp)
                except Exception as e:
                    flipped = []
                    flip_error = str(e)
                else:
                    flip_error = "KiCad did not flip the footprint"
                if not flipped:
                    target_fp.position = old_position
                    _set_orientation_keep_models(target_fp, old_orientation)
                    commit = board.begin_commit()
                    board.update_items([target_fp])
                    board.push_commit(commit, f"Undid move of {reference}")
                    raise IPCRequestError(
                        f"Could not flip {reference} to the other side over IPC (this needs "
                        f"KiCad 10.0.6 or later): {flip_error}. The part was not moved."
                    )
                # Keep the part where it was asked to go, whatever point KiCad
                # flipped it around.
                if (target_fp.position.x, target_fp.position.y) != (new_position.x, new_position.y):
                    target_fp.position = new_position
                    commit = board.begin_commit()
                    board.update_items([target_fp])
                    board.push_commit(commit, f"Moved component {reference}")

            self._notify(
                "component_moved",
                {"reference": reference, "position": {"x": x, "y": y}, "rotation": rotation},
            )

            return True

        except IPCRequestError:
            raise
        except Exception as e:
            logger.error(f"Failed to move component: {e}")
            return False

    def add_3d_model(
        self,
        references: Any,
        model_path: str,
        offset: Optional[Dict[str, float]] = None,
        scale: Optional[Dict[str, float]] = None,
        rotate: Optional[Dict[str, float]] = None,
        replace: bool = True,
    ) -> Dict[str, Any]:
        """Attach a 3D model to one or more placed footprints (live UI update).

        ``references`` may be a single reference ("D1"), a list (["D1","D2"]),
        or "*"/"all" to apply to every footprint on the board.
        """
        try:
            import kipy.board_types as bt

            board = self._get_board()
            footprints = board.get_footprints()

            if isinstance(references, str):
                wanted = [references]
            else:
                wanted = list(references or [])
            apply_all = any(w in ("*", "all") for w in wanted)

            targets = []
            for fp in footprints:
                ref = fp.reference_field.text.value if fp.reference_field else ""
                if apply_all or ref in wanted:
                    targets.append((ref, fp))

            if not targets:
                return {"success": False, "error": f"No footprints matched: {references}"}

            off = offset or {}
            scl = scale or {}
            rot = rotate or {}

            changed = []
            details = []
            for ref, fp in targets:
                defn = fp.definition
                already = [m for m in defn.models if m.filename == model_path]
                if already and not replace:
                    details.append({"reference": ref, "added": False, "note": "already present"})
                    continue
                if already and replace:
                    keep = [
                        it
                        for it in defn.items
                        if not (isinstance(it, bt.Footprint3DModel) and it.filename == model_path)
                    ]
                    defn.items = keep

                from kipy.geometry import Vector3D

                model = bt.Footprint3DModel()
                model.filename = model_path
                model.visible = True
                model.opacity = 1.0
                # scale defaults to 0 on a fresh proto -> force 1 so the body renders
                model.scale = Vector3D.from_xyz(
                    float(scl.get("x", 1.0)), float(scl.get("y", 1.0)), float(scl.get("z", 1.0))
                )
                model.offset = Vector3D.from_xyz(
                    float(off.get("x", 0.0)), float(off.get("y", 0.0)), float(off.get("z", 0.0))
                )
                model.rotation = Vector3D.from_xyz(
                    float(rot.get("x", 0.0)), float(rot.get("y", 0.0)), float(rot.get("z", 0.0))
                )

                defn.add_item(model)
                changed.append(fp)
                details.append({"reference": ref, "added": True, "replaced": len(already)})

            if changed:
                commit = board.begin_commit()
                board.update_items(changed)
                board.push_commit(commit, f"Added 3D model to {len(changed)} footprint(s)")
                self._notify("model_added", {"count": len(changed), "model": model_path})

            return {
                "success": True,
                "model": model_path,
                "updated": len(changed),
                "details": details,
            }

        except Exception as e:
            logger.error(f"Failed to add 3D model: {e}")
            return {"success": False, "error": str(e)}

    def delete_component(self, reference: str) -> bool:
        """Delete a component from the board."""
        try:
            board = self._get_board()
            footprints = board.get_footprints()

            # Find the footprint by reference
            target_fp = None
            for fp in footprints:
                if fp.reference_field and fp.reference_field.text.value == reference:
                    target_fp = fp
                    break

            if not target_fp:
                logger.error(f"Component not found: {reference}")
                return False

            # Remove component
            commit = board.begin_commit()
            board.remove_items([target_fp])
            board.push_commit(commit, f"Deleted component {reference}")

            self._notify("component_deleted", {"reference": reference})

            return True

        except Exception as e:
            logger.error(f"Failed to delete component: {e}")
            return False

    def add_differential_pair(
        self,
        positive: str,
        negative: str,
        start: Any,
        end: Any,
        layer: str,
        width: Optional[float],
        gap: Optional[float],
    ) -> Dict[str, Any]:
        """Create both members together, including net assignments, or drop the edit."""
        from kipy.board_types import Track
        from kipy.geometry import Vector2
        from utils.differential_pair import pair_offset
        from utils.geometry import nm, point_nm, unit_scale

        board = self._get_board()
        layer_id = _copper_layer(board, layer, require_enabled=True)
        if positive == negative:
            raise ValueError("positiveNet and negativeNet must be different")
        nets = {net.name: net for net in board.get_nets()}
        for name in (positive, negative):
            if name not in nets:
                raise ValueError(f"Net '{name}' not found")

        def point(spec: Any) -> Tuple[int, int]:
            if isinstance(spec, dict):
                if "x" in spec and "y" in spec:
                    return point_nm(spec, unit_scale(spec.get("unit", "mm")))
                if "componentRef" in spec and "pad" in spec:
                    ref = spec["componentRef"]
                    for fp in board.get_footprints():
                        if not fp.reference_field or fp.reference_field.text.value != ref:
                            continue
                        for pad in fp.definition.pads:
                            if pad.number == str(spec["pad"]):
                                return pad.position.x, pad.position.y
                    raise ValueError(f"Pad {spec['pad']} not found on {ref}")
            raise ValueError("startPos and endPos require x and y or componentRef and pad")

        x, y = point(start)
        u, v = point(end)
        width_nm = nm(0.25 if width is None else width, MM_TO_NM, positive=True)
        gap_nm = nm(0.2 if gap is None else gap, MM_TO_NM, positive=True)
        ox, oy, length = pair_offset(u - x, v - y, width_nm, gap_nm)
        # Both signs occur at each endpoint. Check the outermost coordinate
        # on each axis before KiCad can narrow it to a signed 32-bit integer.
        if max(max(abs(x), abs(u)) + abs(ox), max(abs(y), abs(v)) + abs(oy)) > 2_147_483_647:
            raise ValueError(
                "Differential pair offset puts a track outside KiCad's coordinate range"
            )

        tracks = []
        for name, sign in ((positive, 1), (negative, -1)):
            track = Track()
            track.start = Vector2.from_xy(x + sign * ox, y + sign * oy)
            track.end = Vector2.from_xy(u + sign * ox, v + sign * oy)
            track.width = width_nm
            track.layer = layer_id  # type: ignore[assignment]
            track.net = nets[name]
            tracks.append(track)

        def endpoints(track: Track) -> Tuple[str, int, int, int, int]:
            return track.net.name, track.start.x, track.start.y, track.end.x, track.end.y

        expected = {endpoints(track) for track in tracks}
        commit = board.begin_commit()
        try:
            created = board.create_items(tracks)
            if len(created) != 2 or {endpoints(item) for item in created} != expected:
                raise RuntimeError(
                    "KiCad did not create both tracks with the requested endpoints and nets"
                )
            assigned = [(item.id, item.net.name) for item in created]
            board.push_commit(commit, "Added differential pair traces")
        except Exception:
            board.drop_commit(commit)
            raise

        pair: Dict[str, Any] = {
            "posNet": positive,
            "negNet": negative,
            "layer": layer,
            "width": width_nm / MM_TO_NM,
            "gap": gap_nm / MM_TO_NM,
            "length": length / MM_TO_NM,
        }

        # Connectivity can change at push time. A read failure after a successful
        # push must not look like a failed edit that the caller should repeat.
        if hasattr(board, "get_items_by_id"):  # kicad-python >= 0.7
            try:
                saved = board.get_items_by_id([uid for uid, _ in assigned])
                nets_by_id = {item.id.value: item.net.name for item in saved}
                for uid, requested in assigned:
                    actual = nets_by_id[uid.value]
                    if actual != requested:
                        pair.setdefault("warnings", []).append(
                            f"KiCad changed the track net from {requested!r} to {actual!r} at commit. "
                            "Check for overlapping copper."
                        )
            except Exception as e:
                logger.warning("Could not verify committed differential pair nets: %s", e)
                pair["warnings"] = [
                    "Tracks were committed but their final nets could not be verified."
                ]
        return pair

    def add_track(
        self,
        start_x: float,
        start_y: float,
        end_x: float,
        end_y: float,
        width: float = 0.25,
        layer: str = "F.Cu",
        net_name: Optional[str] = None,
    ) -> bool:
        """
        Add a track (trace) to the board.

        The track appears immediately in the KiCAD UI. Raises InvalidLayerError,
        before anything is added, for a layer that is not enabled copper.
        An unknown net name raises IPCRequestError.
        """
        check_trace_point(start_x, start_y, "start")
        check_trace_point(end_x, end_y, "end")
        return self.add_track_path([(start_x, start_y), (end_x, end_y)], width, layer, net_name)

    def add_track_path(
        self,
        points: List[Tuple[float, float]],
        width: float,
        layer: str,
        net_name: Optional[str],
    ) -> bool:
        """Add all segments of a validated path in a single undo step."""
        board = self._get_board()
        track_layer = _copper_layer(board, layer)
        net = None
        if net_name:
            net = next((n for n in board.get_nets() if n.name == net_name), None)
            if net is None:
                raise IPCRequestError(f"No net named {net_name!r} on the board")

        try:
            from kipy.board_types import Track
            from kipy.geometry import Vector2
            from kipy.util.units import from_mm

            vertices = [Vector2.from_xy(from_mm(x), from_mm(y)) for x, y in points]
            tracks = []
            for start, end in zip(vertices, vertices[1:]):
                track = Track()
                track.start = start
                track.end = end
                track.width = from_mm(width)
                track.layer = track_layer  # type: ignore[assignment]  # a BoardLayer value
                if net is not None:
                    track.net = net
                tracks.append(track)

            commit = board.begin_commit()
            try:
                board.create_items(tracks[0] if len(tracks) == 1 else tracks)
                board.push_commit(commit, "Added track")
            except Exception:
                board.drop_commit(commit)
                raise

            self._notify(
                "track_added",
                {
                    "start": {"x": points[0][0], "y": points[0][1]},
                    "end": {"x": points[-1][0], "y": points[-1][1]},
                    "width": width,
                    "layer": layer,
                    "net": net_name,
                },
            )
            logger.info(f"Added {len(tracks)} track segment(s) from {points[0]} to {points[-1]} mm")
            return True

        except Exception as e:
            logger.error(f"Failed to add track: {e}")
            return False

    def add_arc_track(
        self,
        start_x: float,
        start_y: float,
        mid_x: float,
        mid_y: float,
        end_x: float,
        end_y: float,
        width: float = 0.25,
        layer: str = "F.Cu",
        net_name: Optional[str] = None,
    ) -> bool:
        """Add a copper arc track to the board.

        As with add_track, the layer may be KiCad's name or the board's own name
        for an enabled copper layer. Raises InvalidLayerError, before anything
        is added, for any other layer.
        """
        arc_layer = _copper_layer(self._get_board(), layer)
        try:
            from kipy.board_types import ArcTrack
            from kipy.geometry import Vector2
            from kipy.util.units import from_mm

            board = self._get_board()

            arc = ArcTrack()
            arc.start = Vector2.from_xy(from_mm(start_x), from_mm(start_y))
            arc.mid = Vector2.from_xy(from_mm(mid_x), from_mm(mid_y))
            arc.end = Vector2.from_xy(from_mm(end_x), from_mm(end_y))
            arc.width = from_mm(width)

            arc.layer = arc_layer  # type: ignore[assignment]  # a BoardLayer value

            if net_name:
                nets = board.get_nets()
                for net in nets:
                    if net.name == net_name:
                        arc.net = net
                        break

            commit = board.begin_commit()
            board.create_items(arc)
            board.push_commit(commit, "Added arc track")

            self._notify(
                "arc_track_added",
                {
                    "start": {"x": start_x, "y": start_y},
                    "mid": {"x": mid_x, "y": mid_y},
                    "end": {"x": end_x, "y": end_y},
                    "width": width,
                    "layer": layer,
                    "net": net_name,
                },
            )
            logger.info(
                f"Added arc track start=({start_x}, {start_y}) mid=({mid_x}, {mid_y}) end=({end_x}, {end_y}) mm"
            )
            return True
        except Exception as e:
            logger.error(f"Failed to add arc track: {e}")
            return False

    def modify_track(
        self,
        uuid: Optional[str] = None,
        width: Optional[float] = None,
        layer: Optional[str] = None,
        net_name: Optional[str] = None,
        position: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Modify an existing track's width/layer/net in place (live UI update).

        The track is found by ``uuid``, else by ``position`` ({x, y, unit}):
        the track or via nearest to it within 1 mm, as on the SWIG path.

        A via UUID works too, as on the SWIG path where board.Tracks()
        includes vias: width sets the via diameter and net reassigns it.

        Unlike add_track's ``layer_map.get(layer, BL_F_Cu)``, an unrecognized
        layer or net name here is a reported error, not a silent fallback —
        modify_trace already shipped once reporting success while writing
        nothing (#515, SWIG side); silently applying a different layer/net
        than the one named is the same failure shape with a different cause.
        """
        try:
            from kipy.board_types import Via
            from kipy.proto.board.board_types_pb2 import BoardLayer
            from kipy.util.units import from_mm

            board = self._get_board()

            candidates = [*board.get_tracks(), *board.get_vias()]
            track = None
            if uuid:
                for candidate in candidates:
                    # track.id is a KIID message; str() gives protobuf text
                    # format ('value: "..."\n'), so compare the value field.
                    if candidate.id.value == uuid:
                        track = candidate
                        break
                if track is None:
                    return {
                        "success": False,
                        "message": "Track not found",
                        "errorDetails": f"No live track or via with uuid '{uuid}'",
                    }
            elif position:
                track, error = self._nearest_track_or_via(candidates, position)
                if error:
                    return error
                # Report the picked track's uuid, as for a uuid lookup.
                uuid = track.id.value
            else:
                return {
                    "success": False,
                    "message": "Missing trace identifier",
                    "errorDetails": "Provide 'traceUuid' or 'position' to identify the trace",
                }

            is_via = isinstance(track, Via)
            modifications = []

            if width is not None:
                if is_via:
                    # Same as SetWidth() on a SWIG via. kipy also resets
                    # the padstack to PST_NORMAL when it sets the diameter.
                    track.diameter = from_mm(width)
                else:
                    track.width = from_mm(width)
                modifications.append(f"width={width}mm")

            if layer is not None:
                if is_via:
                    return {
                        "success": False,
                        "message": "Invalid layer",
                        "errorDetails": "A via spans layers; 'layer' applies to traces only",
                    }
                # kipy enum names follow KiCad's canonical layer names
                # (In3.Cu -> BL_In3_Cu), which covers all 32 copper layers.
                enum_name = "BL_" + layer.replace(".", "_")
                if not layer.endswith(".Cu") or enum_name not in BoardLayer.keys():
                    return {
                        "success": False,
                        "message": "Invalid layer",
                        "errorDetails": f"'{layer}' is not a copper layer name "
                        "(expected F.Cu, B.Cu or In1.Cu..In30.Cu)",
                    }
                track.layer = BoardLayer.Value(enum_name)
                modifications.append(f"layer={layer}")

            if net_name is not None:
                target_net = None
                for net in board.get_nets():
                    if net.name == net_name:
                        target_net = net
                        break
                if target_net is None:
                    return {
                        "success": False,
                        "message": "Invalid net",
                        "errorDetails": f"Net '{net_name}' not found",
                    }
                track.net = target_net
                modifications.append(f"net={net_name}")

            if not modifications:
                return {
                    "success": False,
                    "message": "No modifications specified",
                    "errorDetails": "Provide at least one of: width, layer, net",
                }

            commit = board.begin_commit()
            board.update_items([track])
            board.push_commit(commit, "Modified track")

            self._notify(
                "track_modified",
                {"uuid": uuid, "width": width, "layer": layer, "net": net_name},
            )

            return {
                "success": True,
                "message": f"Modified trace: {', '.join(modifications)}",
                "uuid": uuid,
                "modifications": modifications,
            }
        except Exception as e:
            logger.error(f"Failed to modify track: {e}")
            return {
                "success": False,
                "message": "Failed to modify trace",
                "errorDetails": str(e),
            }

    # Same pick radius as the SWIG delete_trace and modify_trace: nearest
    # track within 1 mm.
    _DELETE_PICK_RADIUS_MM = 1.0

    def _nearest_track_or_via(
        self, items: List[Any], position: Dict[str, Any]
    ) -> Tuple[Any, Optional[Dict[str, Any]]]:
        """The track, arc or via nearest to ``position`` ({x, y, unit}).

        Returns ``(item, None)``, or ``(None, error reply)`` when the unit is
        unknown or nothing lies within the pick radius.
        """
        from kipy.board_types import Via
        from kipy.util.units import to_mm

        unit = position.get("unit") or "mm"
        scale = {"mm": 1.0, "mil": 0.0254, "inch": 25.4}.get(unit)
        if scale is None:
            return None, {
                "success": False,
                "message": "Invalid unit",
                "errorDetails": f"unit must be mm, mil or inch, got '{unit}'",
            }
        px = float(position["x"]) * scale
        py = float(position["y"]) * scale

        def distance(item: Any) -> float:
            if isinstance(item, Via):
                sx = ex = to_mm(item.position.x)
                sy = ey = to_mm(item.position.y)
            else:
                # Arc tracks are measured on their chord, as SWIG does.
                sx, sy = to_mm(item.start.x), to_mm(item.start.y)
                ex, ey = to_mm(item.end.x), to_mm(item.end.y)
            vx, vy = ex - sx, ey - sy
            length_sq = vx * vx + vy * vy
            t = 0.0
            if length_sq > 0:
                t = max(0.0, min(1.0, ((px - sx) * vx + (py - sy) * vy) / length_sq))
            return math.hypot(px - (sx + t * vx), py - (sy + t * vy))

        nearest = None
        best = float("inf")
        for item in items:
            d = distance(item)
            if d < best:
                best, nearest = d, item
        if nearest is None or best >= self._DELETE_PICK_RADIUS_MM:
            return None, {
                "success": False,
                "message": "No track found",
                "errorDetails": "No track found near specified position",
            }
        return nearest, None

    def delete_tracks(
        self,
        uuid: Optional[str] = None,
        position: Optional[Dict[str, Any]] = None,
        net_name: Optional[str] = None,
        layer: Optional[str] = None,
        include_vias: bool = False,
    ) -> Dict[str, Any]:
        """Delete tracks, arc tracks or vias from the live board (#553).

        Mirrors the SWIG delete_trace contract (python/commands/routing.py):
        ``net_name`` bulk-deletes every track on that net (``"*"`` = all nets,
        vias only with ``include_vias``, ``layer`` filters tracks), else
        ``uuid`` deletes one track or via, else ``position`` deletes the track
        or via nearest to that point within 1 mm. SWIG board.Tracks() holds
        tracks, arcs and vias together; kipy lists vias apart, so both lists
        are searched.

        kipy's remove_items() discards KiCad's per-item deletion status, so
        the live board is read back after the commit: a reply only says
        "deleted" when the items are really gone from KiCad.
        """
        try:
            from kipy.board_types import Via

            board = self._get_board()
            tracks = list(board.get_tracks())
            vias = list(board.get_vias())

            targets: List[Any] = []
            if net_name:
                for item in [*tracks, *vias]:
                    item_net = item.net.name if item.net else ""
                    if net_name != "*" and item_net != net_name:
                        continue
                    is_via = isinstance(item, Via)
                    if is_via and not include_vias:
                        continue
                    if layer and not is_via and ipc_layer_name(item.layer) != layer:
                        continue
                    targets.append(item)
                if not targets:
                    return {
                        "success": True,
                        "message": f"Deleted 0 traces on net '{net_name}'",
                        "deletedCount": 0,
                    }
            elif uuid:
                for item in [*tracks, *vias]:
                    # item.id is a KIID message; str() gives protobuf text
                    # ('value: "..."\n'), so compare the value field, the same
                    # id get_tracks()/get_vias() hand out to query_traces.
                    if item.id.value == uuid:
                        targets.append(item)
                        break
                if not targets:
                    return {
                        "success": False,
                        "message": "Track not found",
                        "errorDetails": f"No live track or via with uuid '{uuid}'",
                    }
            elif position:
                nearest, error = self._nearest_track_or_via([*tracks, *vias], position)
                if error:
                    return error
                targets.append(nearest)
            else:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "One of traceUuid, position, or net must be provided",
                }

            wanted = {item.id.value for item in targets}
            commit = board.begin_commit()
            try:
                board.remove_items(targets)
                board.push_commit(commit, f"Deleted {len(targets)} track(s)")
            except Exception as error:
                try:
                    board.drop_commit(commit)
                except Exception:
                    logger.exception("Could not discard failed delete transaction")
                return {
                    "success": False,
                    "message": "KiCad refused to delete the trace",
                    "errorDetails": str(error),
                }

            remaining = {item.id.value for item in [*board.get_tracks(), *board.get_vias()]}
            still_there = sorted(wanted & remaining)
            if still_there:
                return {
                    "success": False,
                    "message": "KiCad did not delete the trace",
                    "errorDetails": (
                        f"{len(still_there)} of {len(wanted)} item(s) are still on the "
                        f"live board: {', '.join(still_there)}"
                    ),
                    "remainingUuids": still_there,
                }

            deleted = sorted(wanted)
            self._notify("tracks_deleted", {"uuids": deleted})
            if net_name:
                message = f"Deleted {len(deleted)} traces on net '{net_name}'"
            elif uuid:
                message = f"Deleted track: {uuid}"
            else:
                message = "Deleted track at specified position"
            return {
                "success": True,
                "message": message,
                "deletedCount": len(deleted),
                "deletedUuids": deleted,
            }
        except Exception as e:
            logger.error(f"Failed to delete track: {e}")
            return {
                "success": False,
                "message": "Failed to delete trace",
                "errorDetails": str(e),
            }

    def add_via(
        self,
        x: float,
        y: float,
        diameter: float = 0.8,
        drill: float = 0.4,
        net_name: Optional[str] = None,
        via_type: str = "through",
    ) -> bool:
        """
        Add a via to the board.

        The via appears immediately in the KiCAD UI.
        """
        try:
            from kipy.board_types import Via
            from kipy.geometry import Vector2
            from kipy.proto.board.board_types_pb2 import ViaType
            from kipy.util.units import from_mm

            board = self._get_board()

            # Create via
            via = Via()
            via.position = Vector2.from_xy(from_mm(x), from_mm(y))
            via.diameter = from_mm(diameter)
            via.drill_diameter = from_mm(drill)

            # Set via type (enum values: VT_THROUGH=1, VT_BLIND_BURIED=2, VT_MICRO=3)
            type_map = {
                "through": ViaType.VT_THROUGH,
                "blind": ViaType.VT_BLIND_BURIED,
                "micro": ViaType.VT_MICRO,
            }
            via.type = type_map.get(via_type, ViaType.VT_THROUGH)

            # Set net if specified
            if net_name:
                nets = board.get_nets()
                for net in nets:
                    if net.name == net_name:
                        via.net = net
                        break

            # Add via with transaction
            commit = board.begin_commit()
            board.create_items(via)
            board.push_commit(commit, "Added via")

            self._notify(
                "via_added",
                {
                    "position": {"x": x, "y": y},
                    "diameter": diameter,
                    "drill": drill,
                    "net": net_name,
                    "type": via_type,
                },
            )

            logger.info(f"Added via at ({x}, {y}) mm")
            return True

        except Exception as e:
            logger.error(f"Failed to add via: {e}")
            return False

    def add_text(
        self,
        text: str,
        x: float,
        y: float,
        layer: str = "F.SilkS",
        size: float = 1.0,
        rotation: float = 0,
        bold: bool = False,
        italic: bool = False,
        thickness: float = 0.15,
        mirror: bool = False,
    ) -> bool:
        """Add board text in millimeters. Raise if KiCad cannot honor the request."""
        from kicad_api.outline import enabled_layer, transaction
        from kipy.board_types import BoardText
        from kipy.geometry import Vector2
        from utils.geometry import nm

        board = self._get_board()

        if not isinstance(text, str) or not text:
            raise ValueError("Expected nonempty board text")
        if not all(isinstance(flag, bool) for flag in (bold, italic, mirror)):
            raise ValueError("bold, italic and mirror must be boolean")
        board_text = BoardText()
        board_text.value = text
        board_text.position = Vector2.from_xy(nm(x, MM_TO_NM), nm(y, MM_TO_NM))
        if type(rotation) not in (int, float) or not math.isfinite(rotation):
            raise ValueError("Invalid text angle")
        board_text.attributes.angle = rotation
        side = nm(size, MM_TO_NM, positive=True)
        board_text.attributes.size = Vector2.from_xy(side, side)
        stroke = nm(thickness, MM_TO_NM, positive=True)
        board_text.attributes.stroke_width = stroke
        board_text.attributes.mirrored = mirror
        board_text.attributes.bold = bold
        board_text.attributes.italic = italic

        board_text.layer = enabled_layer(board, layer)

        # Add text with transaction
        with transaction(board, f"Added text: {text}"):
            (created,) = board.create_items(board_text)
            attrs = created.attributes
            if (
                not created.id.value
                or created.value != text
                or created.layer != board_text.layer
                or created.position != board_text.position
                or (attrs.size.x, attrs.size.y) != (side, side)
                or attrs.stroke_width != stroke
                or math.remainder(attrs.angle - rotation, 360) != 0
                or (attrs.bold, attrs.italic, attrs.mirrored) != (bold, italic, mirror)
            ):
                raise RuntimeError("KiCad returned a different text item")

        # The serialized board only includes committed items.
        if rotation % 360:
            try:
                _check_text_rotation(board, created.id.value, rotation)
            except Exception as error:
                from kicad_api.outline import delete_graphic

                try:
                    delete_graphic(board, {"uuid": created.id.value})
                except Exception as cleanup:
                    raise RuntimeError(
                        f"{error}. Could not confirm removal of {created.id.value}: {cleanup}"
                    ) from error
                raise

        self._notify("text_added", {"text": text, "position": {"x": x, "y": y}, "layer": layer})

        return True

    def get_tracks(self) -> List[Dict[str, Any]]:
        """Get all tracks on the board."""
        try:
            from kipy.util.units import to_mm

            board = self._get_board()
            tracks = board.get_tracks()

            result = []
            for track in tracks:
                try:
                    result.append(
                        {
                            "start": {"x": to_mm(track.start.x), "y": to_mm(track.start.y)},
                            "end": {"x": to_mm(track.end.x), "y": to_mm(track.end.y)},
                            "width": to_mm(track.width),
                            "layer": str(track.layer),
                            "net": track.net.name if track.net else "",
                            "id": track.id.value,
                        }
                    )
                except Exception as e:
                    logger.warning(f"Error processing track: {e}")
                    continue

            return result

        except Exception as e:
            logger.error(f"Failed to get tracks: {e}")
            return []

    def get_vias(self) -> List[Dict[str, Any]]:
        """Get all vias on the board."""
        try:
            from kipy.util.units import to_mm

            board = self._get_board()
            vias = board.get_vias()

            result = []
            for via in vias:
                try:
                    result.append(
                        {
                            "position": {"x": to_mm(via.position.x), "y": to_mm(via.position.y)},
                            "diameter": to_mm(via.diameter),
                            "drill": to_mm(via.drill_diameter),
                            "net": via.net.name if via.net else "",
                            "type": str(via.type),
                            "id": via.id.value,
                        }
                    )
                except Exception as e:
                    logger.warning(f"Error processing via: {e}")
                    continue

            return result

        except Exception as e:
            logger.error(f"Failed to get vias: {e}")
            return []

    def get_nets(self) -> List[Dict[str, Any]]:
        """Get all nets on the board."""
        try:
            board = self._get_board()
            nets = board.get_nets()

            result = []
            for net in nets:
                try:
                    result.append(
                        {"name": net.name, "code": net.code if hasattr(net, "code") else 0}
                    )
                except Exception as e:
                    logger.warning(f"Error processing net: {e}")
                    continue

            return result

        except Exception as e:
            logger.error(f"Failed to get nets: {e}")
            return []

    def add_zone(
        self,
        points: List[Dict[str, float]],
        layer: str = "F.Cu",
        net_name: Optional[str] = None,
        clearance: float = 0.5,
        min_thickness: float = 0.25,
        priority: int = 0,
        fill_mode: str = "solid",
        name: str = "",
        pad_connection: Optional[str] = None,
    ) -> bool:
        """
        Add a copper pour zone to the board.

        The zone appears immediately in the KiCAD UI.

        Args:
            points: List of points defining the zone outline, e.g. [{"x": 0, "y": 0}, ...]
            layer: Layer name (F.Cu, B.Cu, etc.)
            net_name: Net to connect the zone to (e.g., "GND")
            clearance: Clearance from other copper in mm
            min_thickness: Minimum copper thickness in mm
            priority: Zone priority (higher = fills first)
            fill_mode: "solid" or "hatched"
            name: Optional zone name
            pad_connection: "thermal", "solid" or "none"; None keeps KiCad's default

        Raises InvalidLayerError, before anything is added, for a layer that is
        not enabled copper.
        """
        zone_layer = _copper_layer(self._get_board(), layer)
        try:
            from kipy.board_types import Zone, ZoneFillMode, ZoneType
            from kipy.geometry import PolyLine, PolyLineNode, Vector2
            from kipy.proto.board.board_types_pb2 import ZoneConnectionStyle
            from kipy.util.units import from_mm

            board = self._get_board()

            if len(points) < 3:
                logger.error("Zone requires at least 3 points")
                return False

            # Create zone
            zone = Zone()
            zone.type = ZoneType.ZT_COPPER

            zone.layers = [zone_layer]  # type: ignore[list-item]  # a BoardLayer value

            # Set net if specified
            if net_name:
                nets = board.get_nets()
                for net in nets:
                    if net.name == net_name:
                        zone.net = net
                        break

            # Set zone properties
            zone.clearance = from_mm(clearance)
            zone.min_thickness = from_mm(min_thickness)
            zone.priority = priority

            if name:
                zone.name = name

            # Set fill mode. kipy's Zone.fill_mode is a read-only property
            # (its getter reads _proto.copper_settings.fill_mode and there is
            # no setter), so assigning to it raises AttributeError at runtime.
            # Write through the proto, the same way the outline is set below.
            zone._proto.copper_settings.fill_mode = (
                ZoneFillMode.ZFM_HATCHED if fill_mode == "hatched" else ZoneFillMode.ZFM_SOLID
            )

            if pad_connection is not None:
                zone._proto.copper_settings.connection.zone_connection = {
                    "thermal": ZoneConnectionStyle.ZCS_THERMAL,
                    "solid": ZoneConnectionStyle.ZCS_FULL,
                    "none": ZoneConnectionStyle.ZCS_NONE,
                }[pad_connection]

            # Create outline polyline
            outline = PolyLine()
            outline.closed = True

            for point in points:
                x = point.get("x", 0)
                y = point.get("y", 0)
                node = PolyLineNode.from_xy(from_mm(x), from_mm(y))
                outline.append(node)

            # Set the outline on the zone
            # Note: Zone outline is set via the proto directly since kipy
            # doesn't expose a direct setter for creating new zones
            zone._proto.outline.polygons.add()
            zone._proto.outline.polygons[0].outline.CopyFrom(outline._proto)

            # Add zone with transaction
            commit = board.begin_commit()
            board.create_items(zone)
            board.push_commit(commit, f"Added copper zone on {layer}")

            self._notify(
                "zone_added",
                {"layer": layer, "net": net_name, "points": len(points), "priority": priority},
            )

            logger.info(f"Added zone on {layer} with {len(points)} points")
            return True

        except Exception as e:
            logger.error(f"Failed to add zone: {e}")
            return False

    def add_copper_keepout(
        self,
        board_path: str,
        name: str,
        layers: List[str],
        points: List[Dict[str, float]],
    ) -> Dict[str, Any]:
        """Create and verify a live rule area that excludes zone fills only."""
        from kipy.board_types import Zone, ZoneType
        from kipy.geometry import PolyLine, PolyLineNode
        from kipy.proto.board.board_types_pb2 import BoardLayer
        from kipy.util.units import from_mm, to_mm

        if not isinstance(name, str) or not name.strip():
            return {"success": False, "message": "Keepout name must not be empty"}
        if not isinstance(board_path, str) or not board_path.strip():
            return {"success": False, "message": "boardPath must name the open PCB"}
        try:
            vertices = _keepout_polygon_mm(points)
        except ValueError as error:
            return {"success": False, "message": str(error)}
        if (
            not isinstance(layers, list)
            or not layers
            or any(not isinstance(layer, str) for layer in layers)
            or len(set(layers)) != len(layers)
        ):
            return {"success": False, "message": "Select distinct copper layers"}

        copper_layers = {"F.Cu": BoardLayer.BL_F_Cu, "B.Cu": BoardLayer.BL_B_Cu}
        copper_layers.update(
            {f"In{index}.Cu": getattr(BoardLayer, f"BL_In{index}_Cu") for index in range(1, 31)}
        )
        if any(layer not in copper_layers for layer in layers):
            return {"success": False, "message": "Keepout layers must be copper layers"}

        try:
            board = self._get_board()
            live_path = self.get_open_board_path()
            if not live_path or os.path.normcase(
                str(Path(live_path).resolve())
            ) != os.path.normcase(str(Path(board_path).resolve())):
                return {
                    "success": False,
                    "message": f"Requested board is not open in KiCad: {board_path}",
                    "open_board": live_path,
                }
            enabled = {ipc_layer_name(layer) for layer in board.get_enabled_layers()}
        except Exception as error:
            return {"success": False, "message": f"Could not read enabled layers: {error}"}
        disabled = [layer for layer in layers if layer not in enabled]
        if disabled:
            return {
                "success": False,
                "message": f"Copper layer(s) not enabled: {', '.join(disabled)}",
            }

        zone = Zone()
        zone.type = ZoneType.ZT_RULE_AREA
        zone.name = name
        zone.layers = [copper_layers[layer] for layer in layers]
        rule = zone._proto.rule_area_settings
        rule.keepout_copper = True
        rule.keepout_tracks = False
        rule.keepout_vias = False
        rule.keepout_pads = False
        rule.keepout_footprints = False
        outline = PolyLine()
        outline.closed = True
        for x, y in vertices:
            outline.append(PolyLineNode.from_xy(from_mm(x), from_mm(y)))
        zone._proto.outline.polygons.add().outline.CopyFrom(outline._proto)

        commit = board.begin_commit()
        created = None
        try:
            created = board.create_items(zone)
            board.push_commit(commit, f"Added copper keepout {name}")
        except Exception as error:
            try:
                board.drop_commit(commit)
            except Exception as rollback_error:
                logger.exception("Could not discard failed keepout transaction")
                if created is not None:
                    return {
                        "success": False,
                        "status": "mutation_outcome_uncertain",
                        "message": f"KiCad created the keepout but commit and rollback failed: {error}; {rollback_error}",
                    }
            return {"success": False, "message": f"KiCad refused the keepout: {error}"}

        created_id = ""
        if created is not None and len(created) == 1:
            created_id = getattr(
                getattr(getattr(created[0], "_proto", None), "id", None), "value", ""
            )
        response: Dict[str, Any] = {
            "success": True,
            "mutation_applied": True,
            "status": "applied_unverified",
            "name": name,
            "layers": layers,
            "point_count": len(vertices),
            "id": created_id,
            "verified": False,
            "refilled": False,
        }
        try:
            observed = next(
                item
                for item in board.get_zones()
                if created_id and item._proto.id.value == created_id
            )
            observed_points = [
                (to_mm(node.point.x_nm), to_mm(node.point.y_nm))
                for polygon in observed._proto.outline.polygons
                for node in polygon.outline.nodes
            ]
            observed_layers = [ipc_layer_name(layer) for layer in observed.layers]
            observed_rule = observed._proto.rule_area_settings
            verified = (
                observed.type == ZoneType.ZT_RULE_AREA
                and set(observed_layers) == set(layers)
                and observed.name == name
                and observed_rule.keepout_copper
                and not any(
                    (
                        observed_rule.keepout_tracks,
                        observed_rule.keepout_vias,
                        observed_rule.keepout_pads,
                        observed_rule.keepout_footprints,
                    )
                )
                and _same_keepout_outline(observed_points, vertices)
            )
            response.update(
                {
                    "verified": verified,
                    "layers": observed_layers,
                    "points": [{"x": x, "y": y} for x, y in observed_points],
                    "status": "applied" if verified else "applied_readback_mismatch",
                }
            )
        except Exception as error:
            response["readback_error"] = str(error)

        try:
            board.refill_zones()
            response["refilled"] = True
        except Exception as error:
            response["refill_error"] = str(error)
            if response["status"] == "applied":
                response["status"] = "applied_not_refilled"
        try:
            self._notify("rule_area_added", {"id": created_id, "name": name, "layers": layers})
        except Exception:
            logger.exception("Could not emit keepout notification")
        return response

    def get_zones(self) -> List[Dict[str, Any]]:
        """Get all zones on the board."""
        try:
            from kipy.util.units import to_mm

            board = self._get_board()
            zones = board.get_zones()

            result = []
            for zone in zones:
                try:
                    result.append(
                        {
                            "name": zone.name if hasattr(zone, "name") else "",
                            "net": zone.net.name if zone.net else "",
                            "priority": zone.priority if hasattr(zone, "priority") else 0,
                            "layers": (
                                [str(l) for l in zone.layers] if hasattr(zone, "layers") else []
                            ),
                            "filled": zone.filled if hasattr(zone, "filled") else False,
                            "id": zone.id.value if hasattr(zone, "id") else "",
                        }
                    )
                except Exception as e:
                    logger.warning(f"Error processing zone: {e}")
                    continue

            return result

        except Exception as e:
            logger.error(f"Failed to get zones: {e}")
            return []

    def refill_zones(self) -> bool:
        """Refill all copper pour zones."""
        try:
            board = self._get_board()
            board.refill_zones()
            self._notify("zones_refilled", {})
            return True
        except Exception as e:
            logger.error(f"Failed to refill zones: {e}")
            return False

    def get_selection(self) -> List[Dict[str, Any]]:
        """Get currently selected items in the KiCAD UI."""
        try:
            board = self._get_board()
            selection = board.get_selection()

            result = []
            for item in selection:
                result.append(
                    {
                        "type": type(item).__name__,
                        "id": item.id.value if hasattr(item, "id") else "",
                    }
                )

            return result
        except Exception as e:
            logger.error(f"Failed to get selection: {e}")
            return []

    def clear_selection(self) -> bool:
        """Clear the current selection in KiCAD UI."""
        try:
            board = self._get_board()
            board.clear_selection()
            return True
        except Exception as e:
            logger.error(f"Failed to clear selection: {e}")
            return False


# Export for factory
__all__ = ["IPCBackend", "IPCBoardAPI"]
