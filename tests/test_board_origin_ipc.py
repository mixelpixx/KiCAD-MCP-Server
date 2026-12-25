"""set_board_origin / get_board_origin over IPC when KiCad holds the board.

The origins live in the board's design settings. With the board open in
KiCad, editing the file would be overwritten by KiCad's next save, so the
live board is changed through kipy instead.
"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("kipy.proto.board.board_commands_pb2")

from commands.board.origin import get_board_origin_ipc, set_board_origin_ipc  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.proto.board.board_commands_pb2 import BoardOriginType  # noqa: E402

pytestmark = pytest.mark.unit


class _Board:
    document: Any

    def __init__(self) -> None:
        self.origins = {
            BoardOriginType.BOT_DRILL: Vector2.from_xy(62_230_000, 153_670_000),
            BoardOriginType.BOT_GRID: Vector2.from_xy(0, 0),
        }

    def get_origin(self, kind):
        return self.origins[kind]

    def set_origin(self, kind, point):
        self.origins[kind] = point


def test_get_reads_both_origins_in_mm():
    result = get_board_origin_ipc(_Board(), {})
    assert result == {
        "success": True,
        "aux": {"x": 62.23, "y": 153.67},
        "grid": {"x": 0.0, "y": 0.0},
        "unit": "mm",
    }


def test_set_both_in_mils_changes_the_live_board():
    board = _Board()
    result = set_board_origin_ipc(board, {"type": "both", "x": 1000, "y": -500, "unit": "mil"})
    assert result["success"] is True, result
    assert result["origin"] == {"type": "both", "x": 25.4, "y": -12.7, "unit": "mm"}
    for kind in (BoardOriginType.BOT_DRILL, BoardOriginType.BOT_GRID):
        assert (board.origins[kind].x, board.origins[kind].y) == (25_400_000, -12_700_000)


def test_set_both_reports_partial_change_without_retry_or_rollback():
    writes = []

    class GridTimeoutBoard(_Board):
        def set_origin(self, kind, point):
            writes.append(kind)
            if kind == BoardOriginType.BOT_GRID:
                raise TimeoutError("IPC timeout")
            super().set_origin(kind, point)

    board = GridTimeoutBoard()
    result = set_board_origin_ipc(board, {"type": "both", "x": 1, "y": 2})
    assert result["success"] is False
    assert not result.get("_no_open_document")
    assert writes == [BoardOriginType.BOT_DRILL, BoardOriginType.BOT_GRID]
    assert get_board_origin_ipc(board, {})["aux"] == {"x": 1, "y": 2}
    message = result["message"].lower()
    assert "aux origin was already changed" in message
    assert "grid origin could not be confirmed" in message
    assert "check the live values before retrying" in message
    assert "ipc timeout" in message


def test_set_aux_leaves_the_grid_origin():
    board = _Board()
    set_board_origin_ipc(board, {"x": 1, "y": 2})
    assert board.origins[BoardOriginType.BOT_GRID].x == 0
    assert board.origins[BoardOriginType.BOT_DRILL].x == 1_000_000


@pytest.mark.parametrize("value", [3000, -2147.483649, float("inf"), float("nan"), 1e308, 10**400])
def test_invalid_origin_never_reaches_ipc(value):
    board = MagicMock()
    result = set_board_origin_ipc(board, {"type": "both", "x": 1, "y": value})
    assert not result["success"]
    board.set_origin.assert_not_called()


def test_bad_parameters_never_reach_kicad():
    board = MagicMock()
    for params in ({"x": 1}, {"x": "a", "y": 1}, {"x": 1, "y": 1, "unit": "cm"}, {"type": "z"}):
        assert set_board_origin_ipc(board, params)["success"] is False
    board.set_origin.assert_not_called()


def test_kicad_error_is_reported():
    board = SimpleNamespace(get_origin=MagicMock(side_effect=RuntimeError("timeout")))
    result = get_board_origin_ipc(board, {})
    assert result["success"] is False
    assert "timeout" in result["message"]


# --- routing in KiCADInterface -----------------------------------------------


def _iface(board: Any) -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    if board is None:
        iface.ipc_board_api._get_board.side_effect = ConnectionError("No board open in KiCAD")
    else:
        iface.ipc_board_api._get_board.return_value = board
    return iface


def test_both_origin_commands_are_ipc_capable_and_not_guarded():
    from kicad_interface import KiCADInterface

    for command in ("set_board_origin", "get_board_origin"):
        assert command in KiCADInterface.IPC_CAPABLE_COMMANDS
        assert command not in KiCADInterface._BOARD_EDITS_WITHOUT_IPC
        assert command not in KiCADInterface._BOARD_READS_WITHOUT_IPC


def test_handlers_use_the_live_board():
    board = _Board()
    iface = _iface(board)
    set_handler = getattr(iface, iface.IPC_CAPABLE_COMMANDS["set_board_origin"])
    get_handler = getattr(iface, iface.IPC_CAPABLE_COMMANDS["get_board_origin"])
    assert set_handler({"type": "grid", "x": 5, "y": 6})["success"] is True
    assert get_handler({})["grid"] == {"x": 5.0, "y": 6.0}


def test_no_open_board_falls_back_to_the_file():
    from kicad_interface import KiCADInterface

    iface = _iface(None)
    for command in ("set_board_origin", "get_board_origin"):
        assert command in KiCADInterface.FILE_ANSWERABLE_READS
        result = getattr(iface, iface.IPC_CAPABLE_COMMANDS[command])({"x": 1, "y": 2})
        assert result["success"] is False
        assert result["_no_open_document"] is True


def test_board_path_of_another_board_goes_to_the_file_not_the_open_board(tmp_path):
    """boardPath names the board the caller means; the open board must stay untouched."""
    board = _Board()
    iface = _iface(board)
    iface.ipc_backend = SimpleNamespace(
        get_open_board_path=lambda: str(tmp_path / "open.kicad_pcb")
    )
    board.document = SimpleNamespace(
        project=SimpleNamespace(path=str(tmp_path)), board_filename="open.kicad_pcb"
    )
    other = str(tmp_path / "other.kicad_pcb")

    result = getattr(iface, iface.IPC_CAPABLE_COMMANDS["set_board_origin"])(
        {"boardPath": other, "x": 9, "y": 9}
    )
    assert result["success"] is False
    assert result["_no_open_document"] is True
    assert board.origins[BoardOriginType.BOT_DRILL].x == 62_230_000

    same = getattr(iface, iface.IPC_CAPABLE_COMMANDS["set_board_origin"])(
        {"boardPath": str(tmp_path / "open.kicad_pcb"), "x": 9, "y": 9}
    )
    assert same["success"] is True
    assert board.origins[BoardOriginType.BOT_DRILL].x == 9_000_000


def test_get_after_board_switch_reads_requested_file(tmp_path):
    from commands.board.origin import BoardOriginCommands

    path = tmp_path / "requested.kicad_pcb"
    path.write_bytes(b"(kicad_pcb (setup (aux_axis_origin 1 2)))")
    board = _Board()
    board.document = SimpleNamespace(
        project=SimpleNamespace(path=str(tmp_path)), board_filename="other.kicad_pcb"
    )
    iface = _iface(board)
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = str(path)
    iface.command_routes = {"get_board_origin": BoardOriginCommands().get_board_origin}
    with patch.object(board, "get_origin", wraps=board.get_origin) as read_live:
        result = iface.handle_command("get_board_origin", {"boardPath": str(path)})
        read_live.assert_not_called()
    iface.ipc_board_api._get_board.assert_called()
    assert result["success"], result
    assert result["aux"] == {"x": 1, "y": 2}
    assert result["_backend"] == "swig" and result["_realtime"] is False


@pytest.mark.parametrize("mode", ["busy", "getter", "switched", "offline", "missing_api", "ok"])
def test_pinned_origin_never_writes_behind_kicad(tmp_path, mode, monkeypatch):
    import kicad_interface
    from commands.board.origin import BoardOriginCommands

    monkeypatch.setattr(
        kicad_interface.KiCADProcessManager, "is_running", staticmethod(lambda: True)
    )

    path = tmp_path / "open.kicad_pcb"
    original = b"(kicad_pcb (setup))\n"
    path.write_bytes(original)
    board = _Board()
    board.document = SimpleNamespace(
        project=SimpleNamespace(path=str(tmp_path)),
        board_filename="other.kicad_pcb" if mode == "switched" else path.name,
    )
    iface = _iface(None if mode == "getter" else board)
    iface.session_backend = "ipc"
    iface.session_board_path = str(path)
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.is_connected.return_value = mode != "offline"
    iface.ipc_backend.get_open_board_path.return_value = None if mode == "busy" else str(path)
    iface._try_enable_ipc_backend = MagicMock()
    if mode == "missing_api":
        iface.ipc_board_api = None
    write = MagicMock(wraps=BoardOriginCommands().set_board_origin)
    iface.command_routes = {"set_board_origin": write}
    result = iface.handle_command("set_board_origin", {"boardPath": str(path), "x": 9, "y": 9})
    assert path.read_bytes() == original
    write.assert_not_called()
    assert result["success"] is (mode == "ok"), result
    assert board.origins[BoardOriginType.BOT_DRILL].x == (9_000_000 if mode == "ok" else 62_230_000)
    if mode != "ok":
        assert "IPC" in result["message"], result
