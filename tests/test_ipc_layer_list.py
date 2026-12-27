"""Layer names come from the live board, not the IPC enum numbers."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


def interface(board):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    iface.ipc_board_api._board = board
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = "/boards/main.kicad_pcb"
    return iface


def test_renamed_layers_keep_board_order():
    names = {3: "Top side", 34: "Return", 47: "Edge.Cuts", 53: "Assembly"}
    board = SimpleNamespace(
        get_enabled_layers=lambda: list(names), get_layer_name=names.__getitem__
    )
    assert interface(board)._ipc_get_layer_list({}) == {
        "success": True,
        "layers": list(names.values()),
        "count": 4,
    }


@pytest.mark.parametrize("method", ["get_enabled_layers", "get_layer_name"])
def test_live_failure_is_not_an_empty_or_partial_list(method):
    board = MagicMock()
    board.get_enabled_layers.return_value = [3, 34]
    getattr(board, method).side_effect = RuntimeError("read failed")
    result = interface(board)._ipc_get_layer_list({})
    assert not result["success"] and not result.get("_no_open_document")
    assert "read failed" in result["message"]


def test_legacy_kipy_without_layer_name_lookup():
    bt = pytest.importorskip("kipy.board_types")
    board = SimpleNamespace(
        get_enabled_layers=lambda: [bt.BoardLayer.BL_F_Cu, bt.BoardLayer.BL_User_1]
    )
    result = interface(board)._ipc_get_layer_list({})
    assert result["layers"] == ["F.Cu", "User.1"]


def test_no_document_allows_file_read():
    iface = interface(None)
    iface.ipc_backend.get_open_board_path.return_value = None
    assert "get_layer_list" in iface.FILE_ANSWERABLE_READS
    assert iface._ipc_get_layer_list({})["_no_open_document"]
    iface.ipc_backend.get_open_board_path.return_value = "/boards/main.kicad_pcb"
    assert iface._ipc_get_layer_list({})["_no_open_document"]


def test_file_layer_list_without_pcbnew_import():
    path = Path(__file__).resolve().parents[1] / "python/commands/board/layers.py"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import runpy, sys
from types import SimpleNamespace
sys.modules['pcbnew'] = None
commands = runpy.run_path(sys.argv[1])['BoardLayerCommands']
board = SimpleNamespace(GetEnabledLayers=lambda: SimpleNamespace(Seq=lambda: [0, 4]),
    GetLayerName={0:'Front',4:'PWR'}.__getitem__, GetLayerType={0:0,4:1}.__getitem__)
assert commands(board).get_layer_list({})['layers'] == [
    dict(id=0, name='Front', type='signal'), dict(id=4, name='PWR', type='power')]
""",
            str(path),
        ],
        check=True,
    )
