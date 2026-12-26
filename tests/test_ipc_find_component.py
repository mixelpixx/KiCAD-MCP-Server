"""Component search against live footprints."""

from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


@pytest.fixture
def iface():
    from kicad_interface import KiCADInterface

    obj = KiCADInterface.__new__(KiCADInterface)
    obj.ipc_backend = MagicMock()
    obj.ipc_backend.get_open_board_path.return_value = "/board.kicad_pcb"
    obj.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    board = MagicMock()
    board.document = NS(project=NS(path="/"), board_filename="board.kicad_pcb")
    obj.ipc_board_api._board = board
    obj.use_ipc = True
    obj.board = None
    obj._try_enable_ipc_backend = lambda force=False: False
    obj.command_routes = {"find_component": lambda params: dict(success=True, source="file")}
    return obj


def test_search(iface):
    board = iface.ipc_board_api._board

    def fp(ref, value, link, x):
        return NS(
            reference_field=NS(text=NS(value=ref)),
            value_field=NS(text=NS(value=value)),
            definition=NS(id=link),
            position=NS(x=x, y=-500000),
            orientation=NS(degrees=90),
            layer=3,
        )

    board.get_footprints.return_value = [
        fp("R?", "10K", "Lib:0603", 1250000),
        fp("R?", "10k", "Lib:0603", 2000000),
        fp("C1", "10K", "Lib:0603", 0),
        fp("R1", "1K", "Lib:0603", 0),
        fp("R2", "10K", "Lib:0805", 0),
    ]
    board.get_layer_name.return_value = "Top Side"
    result = iface.handle_command(
        "find_component", {"reference": "r", "value": "10k", "footprint": "lib:06"}
    )
    assert result["success"] and result["_realtime"], result
    assert result["matchCount"] == 2
    assert result["components"][0] == dict(
        reference="R?",
        value="10K",
        footprint="Lib:0603",
        position=dict(x=1.25, y=-0.5, unit="mm"),
        rotation=90,
        layer="Top Side",
    )
    assert result["components"][1]["position"]["x"] == 2
    board.get_footprints.assert_called_once_with()
    board.get_layer_name.assert_called_once_with(3)
    board.get_item_bounding_box.assert_not_called()
    assert iface._ipc_find_component({"reference": "R*"}) == dict(
        success=True, matchCount=0, components=[]
    )
    assert iface._ipc_find_component({})["message"] == "Missing search criteria"
    board.get_layer_name.side_effect = RuntimeError("lookup failed")
    assert not iface.handle_command("find_component", {"value": "k"})["success"]


@pytest.mark.parametrize("mode", ["closed", "lost", "changed", "error"])
def test_routing(iface, mode):
    from kicad_api.base import ConnectionError as IPCConnectionError

    api = iface.ipc_board_api
    board = api._board
    if mode == "closed":
        iface.ipc_backend.get_open_board_path.return_value = None
    elif mode == "lost":
        api._get_board = MagicMock(side_effect=IPCConnectionError("closed"))
    elif mode == "changed":
        board.document.board_filename = "other.kicad_pcb"
    else:
        board.get_footprints.side_effect = RuntimeError("read failed")
    result = iface.handle_command("find_component", {"reference": "C1"})
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.get_footprints.assert_not_called()
