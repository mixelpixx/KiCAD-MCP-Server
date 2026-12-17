"""summarize_net_copper over the IPC API (kipy), the path KiCad 11 keeps.

The board is a small stand-in for ``kipy.board.Board``; tracks, arcs, vias
and zones are real kipy objects, so the summary reads the same fields it
reads from a running KiCad.
"""

from types import SimpleNamespace

import pytest

kbt = pytest.importorskip("kipy.board_types")

from commands.net_copper import summarize_net_copper_ipc  # noqa: E402
from kipy.geometry import PolygonWithHoles, PolyLine, PolyLineNode, Vector2  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402

pytestmark = pytest.mark.unit

F_CU = BoardLayer.BL_F_Cu
B_CU = BoardLayer.BL_B_Cu
IN1_CU = BoardLayer.BL_In1_Cu


def _mm(value):
    return int(round(value * 1_000_000))


def _net(name):
    net = kbt.Net()
    net.name = name
    return net


def _via(net, x, y, top=F_CU, bottom=B_CU):
    via = kbt.Via()
    via.position = Vector2.from_xy(_mm(x), _mm(y))
    via.padstack.drill.start_layer = top
    via.padstack.drill.end_layer = bottom
    via.net = _net(net)
    return via


def _track(net, x1, y1, x2, y2, layer=F_CU):
    track = kbt.Track()
    track.start = Vector2.from_xy(_mm(x1), _mm(y1))
    track.end = Vector2.from_xy(_mm(x2), _mm(y2))
    track.layer = layer
    track.net = _net(net)
    return track


def _arc(net, x1, y1, x2, y2, layer=IN1_CU):
    arc = kbt.ArcTrack()
    arc.start = Vector2.from_xy(_mm(x1), _mm(y1))
    arc.mid = Vector2.from_xy(_mm((x1 + x2) / 2), _mm((y1 + y2) / 2 + 1))
    arc.end = Vector2.from_xy(_mm(x2), _mm(y2))
    arc.layer = layer
    arc.net = _net(net)
    return arc


def _zone(net, corners, layers=(F_CU,)):
    zone = kbt.Zone()
    zone.layers = list(layers)
    outline = PolyLine()
    for x, y in corners:
        outline.append(PolyLineNode.from_xy(_mm(x), _mm(y)))
    polygon = PolygonWithHoles()
    polygon.outline = outline
    zone.outline = polygon
    zone.net = _net(net)
    return zone


def _board(tracks, vias, zones, nets=None):
    names = {F_CU: "Top Side", B_CU: "Bottom Side", IN1_CU: "In1.Cu"}
    found = {t.net.name for t in [*tracks, *vias, *zones]}
    net_names = found if nets is None else set(nets)
    return SimpleNamespace(
        get_tracks=lambda: tracks,
        get_vias=lambda: vias,
        get_zones=lambda: zones,
        get_nets=lambda: [_net(name) for name in sorted(net_names)],
        get_layer_name=lambda layer: names[layer],
    )


def test_vias_only_has_no_tracks_and_no_zones():
    board = _board([], [_via("NetL2_1", 1, 1), _via("NetL2_1", 3, 4)], [])
    result = summarize_net_copper_ipc(board, {"net": "NetL2_1"})

    assert result["success"] is True
    assert result["shape"] == "vias_only"
    assert result["summary"] == "Vias only, no tracks and no zones."
    assert (result["trackCount"], result["viaCount"], result["zoneCount"]) == (0, 2, 0)
    assert result["layers"] == ["Bottom Side", "Top Side"]
    assert result["boundingBox"] == {"x1": 1.0, "y1": 1.0, "x2": 3.0, "y2": 4.0, "unit": "mm"}


def test_mixed_net_counts_arcs_as_tracks_and_reads_zone_outline():
    board = _board(
        [_track("GND", 0, 0, 2, 0), _arc("GND", 2, 0, 4, 0), _track("VCC", 9, 9, 9, 10)],
        [_via("GND", 2, 1)],
        [_zone("GND", [(-1, -2), (5, -2), (5, 6)], layers=(F_CU, B_CU))],
    )
    result = summarize_net_copper_ipc(board, {"net": "GND"})

    assert result["shape"] == "mixed"
    assert (result["trackCount"], result["viaCount"], result["zoneCount"]) == (2, 1, 1)
    assert result["summary"] == "2 tracks, 1 via, 1 zone."
    assert result["layers"] == ["Bottom Side", "In1.Cu", "Top Side"]
    assert result["boundingBox"] == {"x1": -1.0, "y1": -2.0, "x2": 5.0, "y2": 6.0, "unit": "mm"}


def test_empty_net_unknown_net_and_missing_name():
    board = _board([], [_via("GND", 0, 0)], [], nets=["GND", "NetL2_2"])
    empty = summarize_net_copper_ipc(board, {"net": "NetL2_2"})
    assert empty["shape"] == "empty"
    assert empty["boundingBox"] is None

    unknown = summarize_net_copper_ipc(board, {"net": "GNDD"})
    assert unknown["success"] is False
    assert "GNDD" in unknown["message"]

    missing = summarize_net_copper_ipc(board, {})
    assert missing["success"] is False
    assert missing["message"] == "Missing net"


def test_kicad_error_is_reported_not_raised():
    def broken():
        raise RuntimeError("KiCad is not responding")

    board = SimpleNamespace(
        get_nets=lambda: [_net("GND")],
        get_tracks=broken,
        get_vias=broken,
        get_zones=broken,
        get_layer_name=lambda layer: "",
    )
    result = summarize_net_copper_ipc(board, {"net": "GND"})
    assert result["success"] is False
    assert "KiCad is not responding" in result["errorDetails"]
