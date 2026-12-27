"""Live zone filters, geometry and routing."""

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
    obj.command_routes = {"query_zones": lambda params: dict(success=True, source="file")}
    return obj


@pytest.fixture
def zone(iface):
    bt = pytest.importorskip("kipy.board_types")
    z = bt.Zone()
    z.type = bt.ZoneType.ZT_COPPER
    z.proto.id.value = "zone-id"
    z.proto.layers.extend([34, 3])
    z.proto.priority = 7
    z.proto.copper_settings.net.name = "GND"
    z.proto.copper_settings.min_thickness.value_nm = 200000
    b = iface.ipc_board_api._board
    b.get_zones.return_value = [z]
    b.get_layer_name.side_effect = {3: "Top", 34: "Bottom"}.__getitem__
    poly = z.proto.outline.polygons.add()
    for x, y in [(25400000, 0), (27400000, 0), (27400000, 3000000)]:
        point = poly.outline.nodes.add().point
        point.x_nm = x
        point.y_nm = y
    b.get_item_bounding_box.return_value = [NS(pos=NS(x=0, y=0), size=NS(x=1, y=1))]
    return z


def test_live_zone(iface, zone):
    result = iface.handle_command("query_zones", {"layer": "B.Cu", "net": "GND"})
    assert result["success"] and result["_realtime"], result
    assert result["zones"] == [
        dict(
            uuid="zone-id",
            net="GND",
            netCode=None,
            layers=["Top", "Bottom"],
            priority=7,
            isFilled=False,
            minThickness=0.2,
            filledArea=0.0,
            boundingBox=dict(x1=25.4, y1=0, x2=27.4, y2=3, unit="mm"),
        )
    ]
    zone.proto.copper_settings.net.code.value = 0
    assert iface._ipc_query_zones({"layer": "Bottom"})["zones"][0]["netCode"] == 0
    for p in ({"net": "VCC"}, {"layer": "In1.Cu"}):
        assert iface._ipc_query_zones(p)["zoneCount"] == 0


@pytest.mark.parametrize("unit,right", [("mm", 25.4), ("inch", 1), ("mil", 1000)])
def test_overlap(iface, zone, unit, right):
    box = dict(x1=0, y1=0, x2=right, y2=1, unit=unit)
    assert iface._ipc_query_zones({"boundingBox": box})["zoneCount"] == 1
    box["x2"] *= 0.9
    assert iface._ipc_query_zones({"boundingBox": box})["zoneCount"] == 0


def test_area(iface, zone):
    zone.proto.filled = True
    for layer in (3, 34):
        poly = zone.proto.filled_polygons.add(layer=layer).shapes.polygons.add()
        for ring, n in [(poly.outline, 3), (poly.holes.add(), 1)]:
            for x, y in [(0, 0), (0, n), (n, n), (n, 0)]:
                point = ring.nodes.add().point
                point.x_nm = x * 1000000
                point.y_nm = y * 1000000
    assert iface._ipc_query_zones({})["zones"][0]["filledArea"] == 16
    poly.outline.nodes.add().arc.SetInParent()
    assert "filledArea" not in iface._ipc_query_zones({})["zones"][0]


def test_missing_outline(iface, zone):
    zone.proto.outline.Clear()
    assert not iface.handle_command("query_zones", {})["success"]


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
        board.get_zones.side_effect = RuntimeError("read failed")
    result = iface.handle_command("query_zones", {})
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.get_zones.assert_not_called()
