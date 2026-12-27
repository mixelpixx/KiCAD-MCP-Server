"""Live footprint geometry: domain separation and file fallback."""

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
    return obj


def test_geometry_dispatch(iface):
    name = "get_component_geometry"
    assert name in iface.IPC_CAPABLE_COMMANDS and name in iface.FILE_ANSWERABLE_READS
    assert name not in iface._BOARD_READS_WITHOUT_IPC
    iface.use_ipc = True
    iface.board = None
    iface._try_enable_ipc_backend = lambda: None
    iface.command_routes = {name: lambda params: dict(success=True, source="file")}
    iface.ipc_board_api._board.get_footprints.return_value = []
    result = iface.handle_command(name, {"reference": "missing"})
    assert result["_realtime"] and result["message"] == "Component not found"
    iface.ipc_backend.get_open_board_path.return_value = None
    result = iface.handle_command(name, {})
    assert not result["_realtime"] and result["source"] == "file"


def test_domains_and_duplicate_references(iface):
    bt = pytest.importorskip("kipy.board_types")
    from kipy.geometry import Box2

    layer = bt.BoardLayer

    def box(x):
        return Box2.from_xywh(x * 1000000, 0, 1000000, 2000000)

    def shape(lid):
        item = bt.BoardShape()
        item.layer = lid
        item.attributes.stroke.width = 50000
        return item

    def fp(ref, items):
        return NS(
            reference_field=NS(text=NS(value=ref)),
            value_field=NS(text=NS(value="1k")),
            definition=NS(items=items, id="Lib:Part"),
            layer=layer.BL_B_Cu,
            orientation=NS(degrees=90),
            position=NS(x=1000000, y=0),
        )

    items = [
        bt.Pad(),
        shape(layer.BL_B_Fab),
        shape(layer.BL_F_SilkS),
        bt.Zone(),
        shape(layer.BL_F_CrtYd),
        shape(layer.BL_B_CrtYd),
    ]
    first = fp("R?", items)
    second = fp("R?", [bt.Pad()])
    third = fp("C1", [])
    board = iface.ipc_board_api._board
    board.get_footprints.return_value = [first, second, third]
    board.get_layer_name.side_effect = lambda lid: "Bottom" if lid == layer.BL_B_Cu else "Custom"
    coords = {id(item): i + 1 for i, item in enumerate(items)}
    coords[id(second.definition.items[0])] = 10
    board.get_item_bounding_box.side_effect = lambda batch, include_text=False: [
        box(coords.get(id(i), 20 if include_text else 30)) for i in batch
    ]
    result = iface._ipc_get_component_geometry({"refs": ["R?"]})
    assert result["success"], result
    a, b = result["geometries"]
    assert a["layer"] == "Bottom" and a["rotation"] == 90
    assert a["raw_bbox"]["min_x"] == 20 and a["text_bbox"]["min_x"] == 30
    assert a["pads_bbox"]["min_x"] == 1 and a["body_bbox"] == a["fab_bbox"]
    assert a["fab_bbox"]["min_x"] == 2 and a["silk_bbox"]["min_x"] == 3
    assert a["keepout_bbox"]["min_x"] == 4
    assert (
        a["courtyardApproximate"]
        and a["courtyard_bbox"]["min_x"] < 5
        and a["courtyard_bbox"]["max_x"] > 7
    )
    assert b["body_bbox"]["min_x"] == 10 and b["courtyard_bbox"] is None
    assert board.get_item_bounding_box.call_count == 2
    assert iface._ipc_get_component_geometry({"ref": "C1"})["geometry"]["body_bbox"]["min_x"] == 20
    board.get_item_bounding_box.side_effect = lambda batch, include_text=False: (
        [box(1)] if include_text else []
    )
    bad = iface._ipc_get_component_geometry({"reference": "C1"})
    assert not bad["success"] and not bad.get("_no_open_document")


def test_wrong_document(iface):
    board = iface.ipc_board_api._board
    board.document.board_filename = "other.kicad_pcb"
    assert not iface._ipc_get_component_geometry({})["success"]
    board.get_footprints.assert_not_called()
