"""Live pad reads must not mix editor geometry with a saved board."""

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
    obj.ipc_board_api._board = MagicMock()
    obj.ipc_board_api._board.document = NS(project=NS(path="/"), board_filename="board.kicad_pcb")
    return obj


@pytest.mark.parametrize("key", ["padName", "padNumber", "pad"])
def test_position_aliases_and_units(iface, key):
    iface.ipc_board_api.get_component_pads = lambda ref: {
        "pads": [
            dict(
                number="1",
                position=dict(x=25.4, y=0, unit="mm"),
                size=dict(x=2.54, y=2.54, unit="mm"),
                net="VCC",
                netCode=7,
            )
        ],
        "componentPosition": dict(x=25.4, y=0, unit="mm"),
    }
    result = iface._ipc_get_pad_position({"reference": "C1", key: 1, "unit": "inch"})
    assert result["position"] == dict(x=1, y=0, unit="inch")
    assert result["size"]["x"] == pytest.approx(0.1)
    assert result["netCode"] == 7 and result["padName"] == "1"
    assert iface._ipc_get_pad_position({"reference": "C1", key: "8"})["message"] == "Pad not found"


@pytest.mark.parametrize("command", ["get_pad_position", "get_pads", "get_net_pads"])
def test_dispatch_and_fallback(iface, command):
    assert command in iface.IPC_CAPABLE_COMMANDS and command in iface.FILE_ANSWERABLE_READS
    assert command not in iface._BOARD_READS_WITHOUT_IPC
    iface.ipc_backend.get_open_board_path.return_value = None
    assert getattr(iface, iface.IPC_CAPABLE_COMMANDS[command])({})["_no_open_document"]


@pytest.fixture
def board(iface):
    board = iface.ipc_board_api._board

    def fp(ref, code):
        net = NS(name="GND", code=NS(value=code), HasField=lambda key: code is not None)
        stack = NS(
            layers=[3, 4, 34],
            copper_layers=[NS(size=NS(x=2540000, y=2540000))],
            drill=NS(diameter=NS(x=254000, y=508000)),
        )
        pad = NS(position=NS(x=25400000, y=0), number="2", net=NS(proto=net), padstack=stack)
        return NS(reference_field=NS(text=NS(value=ref)), definition=NS(pads=[pad]))

    board.get_footprints.return_value = [fp("R1", 7), fp("R2", None)]
    board.get_enabled_layers.return_value = [3, 34]
    board.get_layer_name.side_effect = {3: "Top", 34: "Bottom"}.__getitem__
    box = NS(pos=NS(x=0, y=0), size=NS(x=25400000, y=25400000))
    board.get_item_bounding_box.side_effect = lambda pads: [box] * len(pads)
    return board


def test_filtered_geometry(iface, board):
    result = iface._ipc_get_pads({"refs": ["R1"], "unit": "mil"})
    (row,) = result["pads"]
    assert row["reference"] == "R1" and row["layers"] == ["Top", "Bottom"]
    assert row["drillSize"] == dict(x=10, y=20, unit="mil")
    assert row["bbox"]["width"] == 1000 and row["netCode"] == 7
    assert iface._ipc_get_net_pads({"net": "GND"})["padCount"] == 2
    assert board.get_item_bounding_box.call_count == 2
    assert iface._ipc_get_net_pads({"net": "missing"})["pads"] == []
    assert not iface._ipc_get_net_pads({"netCode": 7})["success"]
    board.get_footprints.return_value.pop()
    assert iface._ipc_get_net_pads({"netCode": 7})["padCount"] == 1
    assert iface._ipc_get_net_pads({"netCode": 0})["pads"] == []


def test_incomplete_bounds_are_not_assigned_to_wrong_pad(iface, board):
    board.get_item_bounding_box.side_effect = lambda pads: []
    result = iface._ipc_get_pads({})
    assert not result["success"] and not result.get("_no_open_document")


def test_wrong_document_is_not_queried(iface, board):
    board.document.board_filename = "other.kicad_pcb"
    assert not iface._ipc_get_pads({})["success"]
    board.get_footprints.assert_not_called()


def test_single_reference_keeps_scalar_drill(iface):
    iface.ipc_board_api.get_component_pads = lambda ref: dict(
        componentPosition=dict(x=25.4, y=0, unit="mm"),
        pads=[dict(number="1", drillSize=0.254, size=None, position=dict(x=0, y=0, unit="mm"))],
    )
    result = iface._ipc_get_pads({"ref": "U1", "unit": "mil"})
    assert result["componentPosition"]["x"] == 1000
    assert result["pads"][0]["drillSize"] == 10


def test_dispatch_live_and_closed(iface, board):
    iface.use_ipc = True
    iface.board = None
    iface._try_enable_ipc_backend = lambda: None
    iface.command_routes = {"get_pads": lambda params: dict(success=True, pads=[])}
    result = iface.handle_command("get_pads", {})
    assert result["_realtime"] and result["padCount"] == 2
    iface.ipc_backend.get_open_board_path.return_value = None
    result = iface.handle_command("get_pads", {})
    assert not result["_realtime"] and result["pads"] == []
