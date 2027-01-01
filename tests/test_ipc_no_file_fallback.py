"""An IPC-pinned session never edits the board file while KiCad may hold the board.

KiCad stops answering while it is busy or shows a dialog. The session used to take
that for a closed KiCad: it moved to the file, edited it under the open editor and
reported success, and KiCad's next save dropped the edit.
"""

import sys
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

import kicad_interface  # noqa: E402
from kicad_interface import KiCADInterface, KiCADProcessManager  # noqa: E402

pytestmark = pytest.mark.unit

CONTENT = "(kicad_pcb)"
LIVE = sorted(set(KiCADInterface.IPC_CAPABLE_COMMANDS) - KiCADInterface.OUTLINE_COMMANDS)
LIVE_EDITS = [c for c in LIVE if c not in KiCADInterface._IPC_BOARD_READS]


class _Backend:
    def __init__(self, board: str) -> None:
        self.connected = True
        self.open_board: Optional[str] = board

    def is_connected(self) -> bool:
        return self.connected

    def connect(self) -> bool:
        if not self.connected:
            raise ConnectionError("KiCad is busy")
        return True

    def get_board(self) -> Any:
        return MagicMock()

    def get_open_board_path(self) -> Optional[str]:
        return self.open_board if self.connected else None


class _Swig:
    def __init__(self, path: Any) -> None:
        self.path = str(path)

    def GetFileName(self) -> str:
        return self.path


@pytest.fixture()
def iface(tmp_path, monkeypatch) -> Any:
    """A session pinned to a board open in a running KiCad."""
    board = tmp_path / "proj.kicad_pcb"
    board.write_text(CONTENT)
    lock = tmp_path / "~proj.kicad_pcb.lck"
    lock.write_text("{}")

    i = KiCADInterface.__new__(KiCADInterface)
    i.running = True
    monkeypatch.setattr(KiCADProcessManager, "is_running", staticmethod(lambda **kw: i.running))
    i.file, i.lock = board, lock
    i.use_ipc = True
    i.ipc_backend = _Backend(str(board))
    i.ipc_board_api = MagicMock()
    i.board = _Swig(board)
    i.session_backend = "ipc"
    i.session_board_path = i._normalize_board_path(board)
    i._last_auto_save_status = None
    i._is_board_healthy = lambda *a, **k: True
    i._update_command_handlers = lambda: None
    i._record_board_signature = lambda: None
    i._refuse_if_schematic_open = lambda command, params: None
    i._safe_load_board = _Swig
    i._auto_save_board = lambda: {"saved": True}
    i.file_calls, i.live_calls = [], []

    def file_route(name: str):
        def run(params: Dict[str, Any]) -> Dict[str, Any]:
            i.file_calls.append(name)
            board.write_text("(kicad_pcb (edited))")
            return {"success": True}

        return run

    def live_route(name: str):
        def run(params: Dict[str, Any]) -> Dict[str, Any]:
            i.live_calls.append(name)
            return {"success": True}

        return run

    names = set(LIVE) | i._BOARD_EDITS_WITHOUT_IPC | i._BOARD_READS_WITHOUT_IPC
    i.command_routes = {n: file_route(n) for n in names}
    for name in LIVE:
        setattr(i, i.IPC_CAPABLE_COMMANDS[name], live_route(name))
    return i


def _nothing_done(i: Any, result: Dict[str, Any]) -> None:
    assert result["success"] is False, result
    assert i.file_calls == [] and i.live_calls == []
    assert i.file.read_text() == CONTENT
    assert i.session_backend == "ipc"


def test_the_read_list_names_ipc_capable_commands():
    assert KiCADInterface._IPC_BOARD_READS <= set(KiCADInterface.IPC_CAPABLE_COMMANDS)
    assert not KiCADInterface._IPC_BOARD_READS & KiCADInterface._BOARD_MUTATING_COMMANDS


@pytest.mark.parametrize(
    "command", sorted(KiCADInterface.FILE_ANSWERABLE_READS - {"set_board_origin"})
)
def test_read_can_fall_back_after_confirmed_absence(iface, command):
    iface.ipc_backend.open_board = None
    handler = MagicMock(return_value=iface._ipc_no_open_board())
    setattr(iface, iface.IPC_CAPABLE_COMMANDS[command], handler)
    result = iface.handle_command(command, {})
    handler.assert_called_once()
    assert result["success"] and result["_backend"] == "swig", result
    assert iface.file_calls == [command]


@pytest.mark.parametrize("command", LIVE)
def test_busy_kicad_stops_the_command(iface, command):
    iface.ipc_backend.connected = False
    result = iface.handle_command(command, {})
    _nothing_done(iface, result)
    assert command in result["message"] and "not answering" in result["message"]
    assert "try again" in result["errorDetails"] and "open_project" in result["errorDetails"]


@pytest.mark.parametrize("command", sorted(KiCADInterface._BOARD_EDITS_WITHOUT_IPC))
def test_busy_kicad_stops_an_edit_without_an_ipc_route(iface, command):
    iface.ipc_backend.connected = False
    result = iface.handle_command(command, {"apply": True})
    _nothing_done(iface, result)
    assert result["boardOpenInKicad"] is True


def test_a_preview_of_another_file_works_while_busy(iface, tmp_path):
    iface.ipc_backend.connected = False
    _nothing_done(iface, iface.handle_command("get_board_2d_view", {"pcbPath": str(iface.file)}))
    other = {"pcbPath": str(tmp_path / "other.kicad_pcb")}
    assert iface.handle_command("get_board_2d_view", other)["success"] is True
    assert iface.file_calls == ["get_board_2d_view"] and iface.live_calls == []
    assert iface.session_backend == "ipc"


def test_a_file_read_while_busy_says_what_it_read(iface):
    iface.ipc_backend.connected = False
    result = iface.handle_command("export_gerbers", {})
    assert result["success"] is True
    assert "not the board open in the KiCad editor" in result["_backend_note"]
    assert iface.session_backend == "ipc"


@pytest.mark.parametrize("command", ["route_trace", "route_differential_pair"])
def test_the_session_continues_when_kicad_answers_again(iface, command):
    iface.ipc_backend.connected = False
    _nothing_done(iface, iface.handle_command(command, {}))
    iface.ipc_backend.connected = True
    result = iface.handle_command(command, {})
    assert result["success"] is True and result["_backend"] == "ipc"
    assert iface.live_calls == [command] and iface.file_calls == []


@pytest.mark.parametrize("command", ["route_trace", "route_differential_pair"])
def test_missing_board_api_stops_the_command(iface, monkeypatch, command):
    def no_board() -> Any:
        raise ConnectionError("busy")

    iface.ipc_backend.get_board = no_board
    monkeypatch.setattr(kicad_interface, "KICAD_BACKEND", "auto")
    _nothing_done(iface, iface.handle_command(command, {}))


@pytest.mark.parametrize("other", [None, "elsewhere/other.kicad_pcb"])
@pytest.mark.parametrize("command", LIVE_EDITS)
def test_an_edit_needs_the_pinned_board_open(iface, command, other):
    iface.ipc_backend.open_board = other
    result = iface.handle_command(command, {})
    _nothing_done(iface, result)
    assert "did not confirm" in result["message"]


@pytest.mark.parametrize("command", ["route_trace", "route_differential_pair", "autoroute"])
def test_a_closed_kicad_moves_the_session_to_the_file(iface, command):
    iface.ipc_backend.connected = False
    iface.running = False
    iface.lock.unlink()
    result = iface.handle_command(command, {})
    assert result["success"] is True and result["_backend"] == "swig"
    assert iface.session_backend == "swig" and iface.file_calls == [command]


@pytest.mark.parametrize("command", ["route_trace", "route_differential_pair", "autoroute"])
def test_a_lock_file_counts_when_no_process_is_seen(iface, command):
    """Process detection misses a KiCad in a sandbox or on another machine."""
    iface.ipc_backend.connected = False
    iface.running = False
    _nothing_done(iface, iface.handle_command(command, {}))


def test_reopening_while_busy_keeps_the_pin(iface):
    iface.ipc_backend.connected = False
    iface._pin_session_backend(str(iface.file))
    assert iface.session_backend == "ipc"


@pytest.mark.parametrize("gone", ["lock", "process"])
def test_reopening_a_closed_board_moves_to_the_file(iface, gone):
    iface.ipc_backend.connected = False
    if gone == "lock":
        iface.lock.unlink()
    else:
        iface.running = False
    iface._pin_session_backend(str(iface.file))
    assert iface.session_backend == "swig"


def test_a_save_as_over_ipc_keeps_the_board_kicad_has_open(iface, tmp_path):
    """KiCad's API saves a copy; edits after it still reach the original."""
    before, copy = iface.session_board_path, tmp_path / "copy.kicad_pcb"
    result = iface._handle_save_as({"boardPath": str(copy)})
    assert result["success"] is True and iface.live_calls == ["save_project"]
    assert iface.session_board_path == before
    assert result["sessionBoardPath"] == before and result["warnings"]
    assert iface.handle_command("route_trace", {})["success"] is True
