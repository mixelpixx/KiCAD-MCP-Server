"""summarize_vias over the IPC API (kipy), the path KiCad 11 keeps.

The board is a small stand-in for ``kipy.board.Board``; the vias are real
kipy ``Via`` objects, so the census reads the same fields it reads from a
running KiCad.
"""

from types import SimpleNamespace

import pytest

kipy_board_types = pytest.importorskip("kipy.board_types")

from commands.via_summary import summarize_vias_ipc  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402

pytestmark = pytest.mark.unit


def _mm(value):
    return int(round(value * 1_000_000))


def _via(net, x, y, drill, top=BoardLayer.BL_F_Cu, bottom=BoardLayer.BL_B_Cu):
    via = kipy_board_types.Via()
    via.position = Vector2.from_xy(_mm(x), _mm(y))
    via.drill_diameter = _mm(drill)
    via.padstack.drill.start_layer = top
    via.padstack.drill.end_layer = bottom
    net_item = kipy_board_types.Net()
    net_item.name = net
    via.net = net_item
    return via


def _board(vias, names=None):
    names = names or {
        BoardLayer.BL_F_Cu: "Top Side",
        BoardLayer.BL_B_Cu: "Bottom Side",
        BoardLayer.BL_In1_Cu: "Inner Layer 1",
    }
    return SimpleNamespace(
        get_vias=lambda: vias,
        get_layer_name=lambda layer: names[layer],
    )


def _sample():
    return _board(
        [
            _via("GND", 1, 1, 0.2),
            _via("GND", 2, 2, 0.2),
            _via("GND", 8, 8, 0.2, bottom=BoardLayer.BL_In1_Cu),
            _via("VCC", 1, 1, 0.4),
        ]
    )


def test_census_groups_drill_and_span_without_listing_vias():
    result = summarize_vias_ipc(_sample(), {"net": "GND"})

    assert result["success"] is True
    assert result["viaCount"] == 3
    assert result["throughAllCopperCount"] == 2
    assert result["drillHistogram"] == [{"drillMm": 0.2, "count": 3}]
    assert "vias" not in result
    spans = {(row["start"], row["end"]): row for row in result["layerSpans"]}
    through = spans[("Top Side", "Bottom Side")]
    assert through["count"] == 2
    assert through["throughAllCopper"] is True
    assert through["canonicalStart"] == "F.Cu"
    assert through["canonicalEnd"] == "B.Cu"
    blind = spans[("Top Side", "Inner Layer 1")]
    assert blind["throughAllCopper"] is False
    assert blind["canonicalEnd"] == "In1.Cu"


def test_rectangle_and_drill_filters():
    board = _sample()
    in_box = summarize_vias_ipc(board, {"boundingBox": {"x1": 0, "y1": 0, "x2": 3, "y2": 3}})
    assert in_box["viaCount"] == 3
    wide = summarize_vias_ipc(board, {"drillMin": 0.3})
    assert wide["viaCount"] == 1
    assert wide["drillHistogram"] == [{"drillMm": 0.4, "count": 1}]


def test_layer_filter_accepts_board_and_canonical_names():
    board = _sample()
    assert summarize_vias_ipc(board, {"endLayer": "In1.Cu"})["viaCount"] == 1
    assert summarize_vias_ipc(board, {"endLayer": "Inner Layer 1"})["viaCount"] == 1
    assert summarize_vias_ipc(board, {"startLayer": "B.Cu"})["viaCount"] == 0


def test_bad_parameters_fail_before_reading_the_board():
    def boom():
        raise AssertionError("board must not be read")

    board = SimpleNamespace(get_vias=boom, get_layer_name=lambda layer: "")
    bad_unit = summarize_vias_ipc(
        board, {"boundingBox": {"x1": 0, "y1": 0, "x2": 1, "y2": 1, "unit": "cm"}}
    )
    assert bad_unit["success"] is False
    bad_drill = summarize_vias_ipc(board, {"drillMin": "wide"})
    assert bad_drill["success"] is False


def test_kicad_error_is_reported_not_raised():
    def broken():
        raise RuntimeError("KiCad is not responding")

    board = SimpleNamespace(get_vias=broken, get_layer_name=lambda layer: "")
    result = summarize_vias_ipc(board, {})
    assert result["success"] is False
    assert "KiCad is not responding" in result["errorDetails"]
