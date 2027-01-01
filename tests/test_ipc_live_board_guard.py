"""Board commands without an IPC route while IPC owns the live board (#606).

IPC owns the live board when the session is pinned to IPC, or when IPC is
connected and KiCad has the board open. A board command with no entry in
IPC_CAPABLE_COMMANDS then used to run its SWIG handler on the server's own
copy of the board and reply success, though the editor never showed it. Now
an edit is refused before anything runs, and a read answers with a
``_backend_note`` saying it reflects the board file, not the editor.
"""

import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

import kicad_interface  # noqa: E402
from kicad_interface import KiCADInterface, KiCADProcessManager  # noqa: E402

pytestmark = pytest.mark.unit


class _Backend:
    def __init__(self, open_board_path: Optional[str], connected: bool = True) -> None:
        self.open_board_path = open_board_path
        self.connected = connected

    def is_connected(self) -> bool:
        return self.connected

    def connect(self) -> bool:
        self.connected = True
        return True

    def get_open_board_path(self) -> Optional[str]:
        return self.open_board_path


class _Board:
    def __init__(self, path: str) -> None:
        self.path = path
        self.value = "1k"

    def GetFileName(self) -> str:
        return self.path


def _iface(
    tmp_path: Path,
    *,
    session: Optional[str],
    gui_board: Optional[str] = "board",
    connected: bool = True,
    use_ipc: bool = True,
    loaded: bool = True,
) -> Any:
    """An interface on proj.kicad_pcb; ``gui_board`` "board" means KiCad has it open."""
    board_path = tmp_path / "proj.kicad_pcb"
    board_path.write_text("(kicad_pcb)")
    open_path = str(board_path) if gui_board == "board" else gui_board

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = use_ipc
    iface.ipc_backend = _Backend(open_path, connected)
    iface.ipc_board_api = MagicMock()
    iface.board = _Board(str(board_path)) if loaded else None
    iface.session_backend = session
    iface.session_board_path = KiCADInterface._normalize_board_path(board_path) if session else None
    iface._board_disk_signature = None
    iface._current_project_path = None
    iface._last_auto_save_status = None
    iface._is_board_healthy = lambda *a, **k: True
    iface._auto_save_board = MagicMock(return_value={"saved": True})
    iface.calls = []

    def edit(name: str):
        def handler(params: Dict[str, Any]) -> Dict[str, Any]:
            iface.calls.append(name)
            if iface.board is not None:
                iface.board.value = "9k"
            return {"success": True, "message": f"{name} done"}

        return handler

    def read(name: str):
        def handler(params: Dict[str, Any]) -> Dict[str, Any]:
            iface.calls.append(name)
            return {"success": True, "items": []}

        return handler

    iface.command_routes = {
        "import_svg_logo": edit("import_svg_logo"),
        "edit_component": edit("edit_component"),
        "batch_move_components": edit("batch_move_components"),
        "suggest_placement": edit("suggest_placement"),
        "sync_schematic_to_board": edit("sync_schematic_to_board"),
        "hierarchical_place": edit("hierarchical_place"),
        "audit_via_nets": read("audit_via_nets"),
        "list_graphics": read("list_graphics"),
        "export_gerbers": read("export_gerbers"),
        "search_symbols": read("search_symbols"),
        "get_project_info": read("get_project_info"),
        "add_schematic_component": edit("add_schematic_component"),
    }
    return iface


def _refused(result: Dict[str, Any], command: str) -> None:
    assert result["success"] is False, result
    assert command in result["message"]
    assert result["boardOpenInKicad"] is True


# --- edits are refused, with no side effect -------------------------------- #


@pytest.mark.parametrize("session", ["ipc", None])
def test_edit_without_ipc_route_is_refused(tmp_path, session):
    iface = _iface(tmp_path, session=session, loaded=session == "ipc")
    result = iface.handle_command("import_svg_logo", {"svgPath": "logo.svg"})

    _refused(result, "import_svg_logo")
    assert "open_project" in result["errorDetails"]
    assert iface.calls == []
    assert iface.board is None or iface.board.value == "1k"
    iface._auto_save_board.assert_not_called()


def test_differential_pair_uses_the_live_board(tmp_path):
    iface = _iface(tmp_path, session="ipc")
    iface.command_routes["route_differential_pair"] = MagicMock()
    iface.ipc_board_api.add_differential_pair.return_value = {"posNet": "P", "negNet": "N"}
    result = iface.handle_command(
        "route_differential_pair",
        {
            "positiveNet": "P",
            "negativeNet": "N",
            "startPos": {"x": 0, "y": 0},
            "endPos": {"x": 5, "y": 0},
        },
    )
    assert result["success"] and result["_backend"] == "ipc"
    iface.ipc_board_api.add_differential_pair.assert_called_once()
    iface.command_routes["route_differential_pair"].assert_not_called()
    iface._auto_save_board.assert_not_called()


@pytest.mark.parametrize(
    "command, params",
    [
        ("sync_schematic_to_board", {"dryRun": True}),
    ],
)
def test_preview_runs_as_a_read(tmp_path, command, params):
    iface = _iface(tmp_path, session="ipc")
    result = iface.handle_command(command, params)

    assert result["success"] is True
    assert iface.calls == [command]
    assert "not the board open in the KiCad editor" in result["_backend_note"]


@pytest.mark.parametrize(
    "command, params",
    [
        ("sync_schematic_to_board", {}),
    ],
)
def test_applying_a_preview_command_is_refused(tmp_path, command, params):
    iface = _iface(tmp_path, session="ipc")
    _refused(iface.handle_command(command, params), command)
    assert iface.calls == []


@pytest.mark.parametrize("params", [{}, {"apply": False}, {"apply": True}])
def test_placement_uses_live_board_for_preview_and_apply(tmp_path, params):
    iface = _iface(tmp_path, session="ipc")
    iface._ipc_suggest_placement = MagicMock(return_value={"success": True})
    result = iface.handle_command("suggest_placement", params)
    assert result["success"] and result["_backend"] == "ipc"
    iface._ipc_suggest_placement.assert_called_once_with(params)
    assert iface.calls == []
    iface._auto_save_board.assert_not_called()


def test_placement_never_downgrades_on_connection_loss(tmp_path):
    iface = _iface(tmp_path, session="ipc", connected=False)
    result = iface.handle_command("suggest_placement", {"apply": True})
    assert not result["success"] and "IPC unavailable" in result["message"]
    assert iface.session_backend == "ipc"
    assert iface.calls == []
    iface._auto_save_board.assert_not_called()


def test_placement_without_board_returns_error(tmp_path):
    iface = _iface(tmp_path, session=None, loaded=False, use_ipc=False, connected=False)
    iface.command_routes["suggest_placement"] = kicad_interface.ComponentCommands(
        board=None, library_manager=MagicMock()
    ).suggest_placement
    result = iface.handle_command("suggest_placement", {})
    assert not result["success"] and "No board" in result["message"]
    iface._auto_save_board.assert_not_called()


def test_placement_respects_file_session(tmp_path):
    iface = _iface(tmp_path, session="swig")
    result = iface.handle_command("suggest_placement", {"apply": True})
    assert result["success"] and result["_backend"] == "swig"
    assert iface.calls == ["suggest_placement"]
    iface._auto_save_board.assert_not_called()


def test_file_session_can_list_graphics_on_open_board(tmp_path):
    iface = _iface(tmp_path, session="swig")
    result = iface.handle_command("list_graphics", {})
    assert result["success"] and result["_backend"] == "swig"
    assert "board file" in result["_backend_note"]
    wrong = iface.handle_command("list_graphics", {"boardPath": str(tmp_path / "other.kicad_pcb")})
    assert not wrong["success"]
    assert iface.calls == ["list_graphics"]
    iface.ipc_board_api._get_board.assert_not_called()
    iface._auto_save_board.assert_not_called()


def test_file_based_edit_of_the_open_board_is_refused(tmp_path):
    iface = _iface(tmp_path, session=None, loaded=False)
    board = str(tmp_path / "proj.kicad_pcb")
    _refused(iface.handle_command("hierarchical_place", {"boardPath": board}), "hierarchical_place")
    assert iface.calls == []


def test_file_based_edit_of_another_board_runs(tmp_path):
    iface = _iface(tmp_path, session=None, loaded=False)
    other = tmp_path / "other.kicad_pcb"
    other.write_text("(kicad_pcb)")
    result = iface.handle_command("hierarchical_place", {"boardPath": str(other)})

    assert result["success"] is True
    assert iface.calls == ["hierarchical_place"]


# --- reads answer with a note ---------------------------------------------- #


@pytest.mark.parametrize("session", ["ipc", None])
@pytest.mark.parametrize("command", ["audit_via_nets", "export_gerbers"])
def test_read_without_ipc_route_answers_with_a_note(tmp_path, session, command):
    iface = _iface(tmp_path, session=session, loaded=session == "ipc")
    result = iface.handle_command(command, {})

    assert result["success"] is True
    assert iface.calls == [command]
    note = result["_backend_note"]
    assert "board file (or the server's copy of it)" in note
    assert "not the board open in the KiCad editor" in note and "save_board" in note


# --- nothing changes outside an IPC-owned live board ----------------------- #


@pytest.mark.parametrize(
    "state",
    [
        {"session": "swig"},  # pinned to SWIG, IPC still connected
        {"session": None, "use_ipc": False, "connected": False},  # no IPC
        {"session": None, "gui_board": None},  # KiCad open, no board open
        {"session": None, "gui_board": "/elsewhere/other.kicad_pcb"},
        {"session": "ipc", "connected": False},  # pinned, but KiCad was closed
    ],
)
def test_no_change_unless_ipc_owns_the_live_board(tmp_path, state, monkeypatch):
    monkeypatch.setattr(KiCADProcessManager, "is_running", staticmethod(lambda: False))
    iface = _iface(tmp_path, **state)
    iface._safe_load_board = _Board
    iface._update_command_handlers = lambda: None

    edit = iface.handle_command("import_svg_logo", {"svgPath": "logo.svg"})
    read = iface.handle_command("audit_via_nets", {})

    assert edit["success"] is True
    assert iface.board.value == "9k"
    iface._auto_save_board.assert_called_once()
    assert read["success"] is True
    assert "_backend_note" not in read
    assert iface.calls == ["import_svg_logo", "audit_via_nets"]


@pytest.mark.parametrize(
    "command", ["search_symbols", "get_project_info", "add_schematic_component"]
)
def test_commands_off_the_board_are_not_affected(tmp_path, command):
    iface = _iface(tmp_path, session="ipc")
    iface._refuse_if_schematic_open = lambda command, params: None
    result = iface.handle_command(command, {})

    assert result["success"] is True
    assert iface.calls == [command]
    assert "_backend_note" not in result


# --- KiCad started after the server ---------------------------------------- #


def _started_without_kicad(tmp_path, monkeypatch, *, kicad_running: bool) -> Any:
    """The server started with KiCad closed; KiCad may since have opened the board."""
    iface = _iface(tmp_path, session=None, use_ipc=False, connected=False, loaded=False)
    late_backend = iface.ipc_backend
    iface.ipc_backend = None
    iface.process_checks = 0

    def is_running() -> bool:
        iface.process_checks += 1
        return kicad_running

    monkeypatch.setattr(kicad_interface, "KICAD_BACKEND", "auto")
    monkeypatch.setattr(kicad_interface.KiCADProcessManager, "is_running", staticmethod(is_running))
    monkeypatch.setattr("kicad_api.ipc_backend.IPCBackend", lambda: late_backend)
    iface.command_routes["is_dirty"] = iface._handle_is_dirty
    return iface


def test_file_based_edit_after_kicad_started_late_is_refused(tmp_path, monkeypatch):
    iface = _started_without_kicad(tmp_path, monkeypatch, kicad_running=True)
    board = str(tmp_path / "proj.kicad_pcb")
    result = iface.handle_command("hierarchical_place", {"boardPath": board})

    _refused(result, "hierarchical_place")
    assert iface.calls == []
    assert iface.use_ipc is True


def test_read_after_kicad_started_late_answers_with_a_note(tmp_path, monkeypatch):
    iface = _started_without_kicad(tmp_path, monkeypatch, kicad_running=True)
    result = iface.handle_command("audit_via_nets", {})

    assert result["success"] is True
    assert iface.calls == ["audit_via_nets"]
    assert "not the board open in the KiCad editor" in result["_backend_note"]


def test_dirty_after_kicad_started_late_is_unknown(tmp_path, monkeypatch):
    iface = _started_without_kicad(tmp_path, monkeypatch, kicad_running=True)
    result = iface.handle_command("is_dirty", {})

    assert result["dirty"] is None
    assert result["dirtyReason"] == "Dirty state is unavailable for the live IPC-owned board"


def test_kicad_still_closed_changes_nothing(tmp_path, monkeypatch):
    iface = _started_without_kicad(tmp_path, monkeypatch, kicad_running=False)
    board = str(tmp_path / "proj.kicad_pcb")
    edit = iface.handle_command("hierarchical_place", {"boardPath": board})
    read = iface.handle_command("audit_via_nets", {})

    assert edit["success"] is True and read["success"] is True
    assert "_backend_note" not in read
    assert iface.calls == ["hierarchical_place", "audit_via_nets"]
    assert iface.use_ipc is False


@pytest.mark.parametrize(
    "command, session",
    [
        ("search_symbols", None),  # not a board command
        ("edit_component", "swig"),  # session pinned to SWIG
    ],
)
def test_late_kicad_check_is_skipped(tmp_path, monkeypatch, command, session):
    iface = _started_without_kicad(tmp_path, monkeypatch, kicad_running=True)
    iface.session_backend = session
    iface.board = _Board(str(tmp_path / "proj.kicad_pcb"))
    result = iface.handle_command(command, {})

    assert result["success"] is True
    assert iface.calls == [command]
    assert iface.process_checks == 0
    assert iface.use_ipc is False


# --- every board command is IPC-capable or handled by the guard ------------ #

# Routes that do not reach the board this session edits, with the reason.
_NOT_LIVE_BOARD_COMMANDS = {
    **dict.fromkeys(
        [
            "create_project",
            "open_project",
            "close_project",
            "open_board",
            "reload_board",
            "save_board",
            "save_as",
            "is_dirty",
            "discard_or_reload",
            "snapshot_project",
            "get_project_info",
            "create_board_from_schematic",
        ],
        "loads, saves, copies or creates the project; not an edit of the open board",
    ),
    **dict.fromkeys(
        ["set_layer_constraints", "set_voltage_clearance_rules"],
        "writes the .kicad_dru rules file, not the board",
    ),
    **dict.fromkeys(
        [
            "get_backend_state",
            "get_backend_info",
            "check_kicad_ui",
            "launch_kicad_ui",
            "_warmup",
            "check_freerouting",
        ],
        "reports or starts the server, KiCad or Freerouting",
    ),
    **dict.fromkeys(
        [
            "install_gui_driver",
            "uninstall_gui_driver",
            "kicad_gui_tree",
            "kicad_gui_click",
            "kicad_run_action_plugin",
            "kicad_gui_wait_for",
            "kicad_gui_screenshot",
            "kicad_pcb_snapshot",
            "kicad_reload_and_open_plugin",
            "kicad_run_drc",
            "kicad_gui_tree_atspi",
            "kicad_gui_click_atspi",
        ],
        "drives the KiCad GUI itself",
    ),
    **dict.fromkeys(
        [
            "list_libraries",
            "search_footprints",
            "list_library_footprints",
            "get_footprint_info",
            "list_symbol_libraries",
            "search_symbols",
            "list_library_symbols",
            "get_symbol_info",
            "list_symbol_pins",
            "batch_list_symbol_pins",
            "set_symbol_pin_type",
            "find_duplicate_symbols",
            "repair_flat_symbols",
            "update_symbol_from_library",
            "add_library_symbol_property",
            "create_footprint",
            "create_footprint_from_image",
            "edit_footprint_pad",
            "add_footprint_3d_model",
            "import_3d_model",
            "list_footprint_libraries",
            "register_footprint_library",
            "create_symbol",
            "delete_symbol",
            "list_symbols_in_library",
            "register_symbol_library",
            "add_symbol_property",
            "validate_symbol_library",
            "list_library_table",
            "remove_library_table_entry",
            "set_library_table_uri",
            "import_symbol",
            "export_symbol",
            "rename_symbol",
        ],
        "symbol and footprint libraries, 3D models, library tables",
    ),
    **dict.fromkeys(
        [
            "download_jlcpcb_database",
            "search_jlcpcb_parts",
            "get_jlcpcb_part",
            "get_jlcpcb_database_stats",
            "suggest_jlcpcb_alternatives",
            "digikey_test_connection",
            "digikey_search_parts",
            "digikey_check_library_availability",
            "enrich_datasheets",
            "get_datasheet_url",
        ],
        "parts catalogues and datasheets",
    ),
    **dict.fromkeys(
        [
            "import_eagle_project",
            "import_pcb",
        ],
        "converts another tool's design into new KiCad files",
    ),
    **dict.fromkeys(
        ["list_variants", "create_variant", "get_component_variant", "export_variant_bom"],
        "assembly variants in the schematic and project files",
    ),
}


def _routes() -> set:
    source = Path(kicad_interface.__file__).read_text(encoding="utf-8")
    start = source.index("self.command_routes = {")
    block = source[start : source.index("\n        }\n", start)]
    return set(re.findall(r'^\s+"([a-z_0-9]+)":', block, re.M))


# Schematic tools that only read: they never reach the board.
_SCHEMATIC_READS = {
    "check_schematic_legibility",
    "export_netlist",
    "export_sch_bom",
    "export_sch_dxf",
    "export_sch_hpgl",
    "export_sch_pdf",
    "export_sch_ps",
    "export_sch_python_bom",
    "export_sch_svg",
    "export_schematic_pdf",
    "export_schematic_svg",
    "find_orphaned_wires",
    "find_overlapping_elements",
    "find_wires_crossing_symbols",
    "generate_netlist",
    "get_elements_in_region",
    "get_net_at_point",
    "get_net_connections",
    "get_schematic_component",
    "get_schematic_pin_locations",
    "get_schematic_view",
    "get_schematic_view_region",
    "get_sheet_properties",
    "get_wire_connections",
    "list_floating_labels",
    "list_schematic_components",
    "list_schematic_labels",
    "list_schematic_libraries",
    "list_schematic_nets",
    "list_schematic_rectangles",
    "list_schematic_texts",
    "list_schematic_wires",
    "load_schematic",
    "run_erc",
    "validate_schematic",
}


def test_every_board_command_is_ipc_capable_or_guarded():
    routes = _routes()
    ipc = set(KiCADInterface.IPC_CAPABLE_COMMANDS) | KiCADInterface.IPC_DIRECT_COMMANDS
    edits = KiCADInterface._BOARD_EDITS_WITHOUT_IPC
    reads = KiCADInterface._BOARD_READS_WITHOUT_IPC
    schematic = KiCADInterface._SCHEMATIC_MUTATING_COMMANDS | _SCHEMATIC_READS
    exempt = set(_NOT_LIVE_BOARD_COMMANDS) | schematic

    unclassified = routes - ipc - edits - reads - exempt
    assert unclassified == set(), "classify these for the #606 guard"

    # Each route is in one class only, and every class names real routes.
    for a, b in [(ipc, edits), (ipc, reads), (edits, reads), (edits | reads, exempt)]:
        assert not a & b
    assert edits | reads <= routes
    assert set(_NOT_LIVE_BOARD_COMMANDS) | _SCHEMATIC_READS <= routes


def test_auto_saved_board_mutations_are_guarded():
    """A board mutation that auto-saves on SWIG is an edit, unless it is not a board edit."""
    not_board_edits = {"connect_to_net", "connect_passthrough", "create_board_from_schematic"}
    mutating = KiCADInterface._BOARD_MUTATING_COMMANDS - set(KiCADInterface.IPC_CAPABLE_COMMANDS)
    assert mutating - not_board_edits <= KiCADInterface._BOARD_EDITS_WITHOUT_IPC
    assert not_board_edits <= KiCADInterface._SCHEMATIC_MUTATING_COMMANDS | {
        "create_board_from_schematic"
    }


def test_previews_belong_to_guarded_edits():
    edits = KiCADInterface._BOARD_EDITS_WITHOUT_IPC
    assert set(KiCADInterface._BOARD_WRITE_CONDITIONS) <= edits
