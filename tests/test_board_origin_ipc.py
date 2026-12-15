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


def test_set_aux_leaves_the_grid_origin():
    board = _Board()
    set_board_origin_ipc(board, {"x": 1, "y": 2})
    assert board.origins[BoardOriginType.BOT_GRID].x == 0
    assert board.origins[BoardOriginType.BOT_DRILL].x == 1_000_000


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
