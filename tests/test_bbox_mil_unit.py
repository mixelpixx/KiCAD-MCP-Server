"""query_zones and the IPC query_traces read a boundingBox given in mil as mil.

``tool_schemas.py`` declares ``boundingBox.unit`` as ``mm``, ``mil`` or
``inch``. ``query_zones`` scaled every unit other than mm as inch, so a box
in mil was read as inch, 1000 times too large. The IPC ``query_traces``
scaled only inch and read mil as mm, 39.37 times too large. The SWIG
``query_traces`` already handled mil.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = [pytest.mark.unit, pytest.mark.stub_pcbnew]

MM = 1_000_000


def _zone(x1_mm, y1_mm, x2_mm, y2_mm):
    zone = MagicMock(name="zone")
    zone.GetNetname.return_value = "GND"
    zone.GetLayerSet.side_effect = RuntimeError("no layer set")
    zone.GetMinThickness.return_value = 0
    zone.GetFilledArea.return_value = 0
    bb = zone.GetBoundingBox.return_value
    bb.GetLeft.return_value, bb.GetTop.return_value = x1_mm * MM, y1_mm * MM
    bb.GetRight.return_value, bb.GetBottom.return_value = x2_mm * MM, y2_mm * MM
    return zone


def _query(bbox):
    from commands.routing import RoutingCommands

    board = MagicMock(name="board")
    board.Zones.return_value = [_zone(50, 50, 60, 60)]
    board.GetLayerName.return_value = "F.Cu"
    return RoutingCommands(board=board).query_zones({"boundingBox": bbox})


@pytest.mark.parametrize(
    "bbox, count",
    [
        # 0..1000 mil is 0..25.4 mm: no overlap with the 50..60 mm zone
        ({"x1": 0, "y1": 0, "x2": 1000, "y2": 1000, "unit": "mil"}, 0),
        # 0..2500 mil is 0..63.5 mm: overlaps
        ({"x1": 0, "y1": 0, "x2": 2500, "y2": 2500, "unit": "mil"}, 1),
        ({"x1": 0, "y1": 0, "x2": 1, "y2": 1, "unit": "inch"}, 0),
        ({"x1": 0, "y1": 0, "x2": 3, "y2": 3, "unit": "inch"}, 1),
        ({"x1": 0, "y1": 0, "x2": 25, "y2": 25}, 0),
        ({"x1": 55, "y1": 55, "x2": 70, "y2": 70, "unit": "mm"}, 1),
    ],
)
def test_bounding_box_unit(bbox, count) -> None:
    result = _query(bbox)

    assert result["success"] is True, result
    assert result["zoneCount"] == count


def _ipc_query_traces(bbox):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock(name="ipc_board_api")
    # one trace from (50, 50) to (60, 60) mm
    iface.ipc_board_api.get_tracks.return_value = [
        {
            "id": "t1",
            "net": "GND",
            "layer": "F.Cu",
            "width": 0.25,
            "start": {"x": 50, "y": 50},
            "end": {"x": 60, "y": 60},
        }
    ]
    return iface._ipc_query_traces({"boundingBox": bbox})


@pytest.mark.parametrize(
    "bbox, count",
    [
        # 2000..2200 mil is 50.8..55.88 mm: holds neither end of the trace
        ({"x1": 2000, "y1": 2000, "x2": 2200, "y2": 2200, "unit": "mil"}, 0),
        # 1900..2100 mil is 48.26..53.34 mm: holds the start
        ({"x1": 1900, "y1": 1900, "x2": 2100, "y2": 2100, "unit": "mil"}, 1),
        ({"x1": 1.9, "y1": 1.9, "x2": 2.1, "y2": 2.1, "unit": "inch"}, 1),
        ({"x1": 45, "y1": 45, "x2": 55, "y2": 55}, 1),
    ],
)
def test_ipc_query_traces_bounding_box_unit(bbox, count) -> None:
    result = _ipc_query_traces(bbox)

    assert result["success"] is True, result
    assert result["traceCount"] == count
