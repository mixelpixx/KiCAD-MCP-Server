"""Tests for the add_gnd_stitching_vias MCP tool.

Uses mocked pcbnew objects so the suite runs under both the conftest
stub and a real pcbnew install. The math/orchestration is what we want
to lock in — the actual KiCad SWIG calls are wafer-thin wrappers.

Approach ported from morningfire-pcb-automation
(https://github.com/NiNjA-CodE/morningfire-pcb-automation,
scripts/ground/add_gnd_vias.py). These tests pin the placement
contract: all-layer collision check, in-zones membership filtering,
clump prevention, geometry validation.
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

PYTHON_DIR = Path(__file__).parent.parent / "python"
sys.path.insert(0, str(PYTHON_DIR))

# Need pcbnew imported (real or stubbed) before RoutingCommands.
import pcbnew  # noqa: F401, E402
from commands.routing import RoutingCommands, _point_to_segment_distance_nm  # noqa: E402

# ---------------------------------------------------------------------------
# Fixture helpers — build a fake board with controllable obstacles.
# ---------------------------------------------------------------------------


def _mm(v):
    return int(round(v * 1_000_000))


def _bbox(left_mm, top_mm, right_mm, bottom_mm):
    bb = MagicMock()
    bb.GetLeft.return_value = _mm(left_mm)
    bb.GetTop.return_value = _mm(top_mm)
    bb.GetRight.return_value = _mm(right_mm)
    bb.GetBottom.return_value = _mm(bottom_mm)
    bb.GetWidth.return_value = _mm(right_mm - left_mm)
    bb.GetHeight.return_value = _mm(bottom_mm - top_mm)
    return bb


def _vector(x_mm, y_mm):
    v = MagicMock()
    v.x = _mm(x_mm)
    v.y = _mm(y_mm)
    return v


def _track(net_code, x1, y1, x2, y2, width_mm=0.2):
    """A segment-style track on the given net."""
    t = MagicMock()
    t.GetNetCode.return_value = net_code
    t.GetStart.return_value = _vector(x1, y1)
    t.GetEnd.return_value = _vector(x2, y2)
    t.GetWidth.return_value = _mm(width_mm)
    t.GetClass.return_value = "PCB_TRACK"  # routing code checks via GetClass()
    return t


def _via(net_code, x, y, size_mm=0.8, drill_mm=0.4):
    """A through-hole via on the given net."""
    v = MagicMock()
    v.GetNetCode.return_value = net_code
    v.GetPosition.return_value = _vector(x, y)
    v.GetWidth.return_value = _mm(size_mm)
    # KiCad 9+ vias expose GetFrontWidth(), which _via_front_width() prefers in
    # order to avoid the "GetWidth called without a layer argument" assert. A
    # bare MagicMock auto-creates that attribute and int() of the resulting mock
    # is 1, which would silently shrink every via here to 1 nm and quietly
    # destroy the obstacle-radius margins these tests exist to pin. Set it
    # explicitly so the double matches the real KiCad 9/10 object.
    v.GetFrontWidth.return_value = _mm(size_mm)
    v.GetDrill.return_value = _mm(drill_mm)
    v.GetClass.return_value = "PCB_VIA"  # routing code checks via GetClass()
    return v


def _pad(net_code, x, y, size_x_mm=1.0, size_y_mm=1.0):
    p = MagicMock()
    p.GetNetCode.return_value = net_code
    p.GetPosition.return_value = _vector(x, y)
    sz = MagicMock()
    sz.x = _mm(size_x_mm)
    sz.y = _mm(size_y_mm)
    p.GetSize.return_value = sz
    return p


def _footprint(ref, x_mm, y_mm, pads=(), zones=()):
    fp = MagicMock()
    fp.GetReference.return_value = ref
    fp.GetPosition.return_value = _vector(x_mm, y_mm)
    fp.Pads.return_value = list(pads)
    fp.Zones.return_value = list(zones)
    return fp


def _net(code, name):
    n = MagicMock()
    n.GetNetCode.return_value = code
    n.GetNetname.return_value = name
    return n


def _board(
    *,
    width_mm=60.0,
    height_mm=40.0,
    gnd_code=1,
    gnd_name="GND",
    tracks=(),
    pads=(),
    footprints=(),
    other_vias=(),
    zones=(),
    extra_nets=None,
):
    """Build a fake pcbnew BOARD with the supplied obstacles."""
    board = MagicMock()

    nets_by_name = MagicMock()
    name_lookup = {gnd_name: _net(gnd_code, gnd_name)}
    if extra_nets:
        for code, name in extra_nets.items():
            name_lookup[name] = _net(code, name)
    nets_by_name.has_key.side_effect = lambda k: k in name_lookup  # noqa: W601
    nets_by_name.__getitem__.side_effect = lambda k: name_lookup[k]

    netinfo = MagicMock()
    netinfo.NetsByName.return_value = nets_by_name
    board.GetNetInfo.return_value = netinfo

    board.GetBoardEdgesBoundingBox.return_value = _bbox(0, 0, width_mm, height_mm)
    board.GetTracks.return_value = list(tracks) + list(other_vias)
    board.GetFootprints.return_value = list(footprints)
    board.Zones.return_value = list(zones)

    # Layer IDs (just need stable numbers)
    layer_map = {"F.Cu": 0, "B.Cu": 31}
    board.GetLayerID.side_effect = lambda n: layer_map.get(n, -1)

    return board


def _cmd(board):
    cc = RoutingCommands.__new__(RoutingCommands)
    cc.board = board
    return cc


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_grid_strategy_fills_empty_board():
    board = _board(width_mm=20, height_mm=20)
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["grid"],
            "spacing": 5.0,
            "edgeMargin": 0.5,
            "dryRun": True,
        }
    )
    assert out["success"], out
    placed = out["placed"]
    # edgeMargin is measured to the via copper (0.6 mm via -> centre 0.8 mm in):
    # grid from 0.8 to 19.2 stepping 5 -> {0.8, 5.8, 10.8, 15.8} -> 4*4 = 16
    assert len(placed) == 16
    assert out["summary"]["placed_count"] == 16
    # All placements inside the edge bounds
    for p in placed:
        assert 0.8 <= p["x"] <= 19.2 and 0.8 <= p["y"] <= 19.2


@pytest.mark.unit
def test_collision_blocks_via_near_signal_track():
    # Signal track on B.Cu (net code 2) crossing the middle of the board.
    track = _track(net_code=2, x1=0, y1=10.5, x2=20, y2=10.5, width_mm=0.5)
    board = _board(width_mm=20, height_mm=20, tracks=[track])
    no_collision = _cmd(_board(width_mm=20, height_mm=20)).add_gnd_stitching_vias(
        {
            "strategies": ["grid"],
            "spacing": 5.0,
            "edgeMargin": 0.5,
            "dryRun": True,
        }
    )
    with_collision = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["grid"],
            "spacing": 5.0,
            "edgeMargin": 0.5,
            "dryRun": True,
        }
    )
    assert len(with_collision["placed"]) < len(
        no_collision["placed"]
    ), "track at y=10.5 must block at least one grid point"
    # Specifically the row at y=10.8 should be blocked (the only one within
    # the track's collision distance for a 5mm grid).
    for p in with_collision["placed"]:
        # via radius 0.3 + track half-width 0.25 + clearance 0.2 = 0.75mm
        # the track is at y=10.5, so any via with |y - 10.5| < 0.75 should be blocked
        assert (
            abs(p["y"] - 10.5) >= 0.749
        ), f"via at y={p['y']} should have been blocked by track at y=10.5"


@pytest.mark.unit
def test_gnd_net_obstacles_are_ignored():
    """Vias and tracks already on GND should NOT block new stitching vias."""
    gnd_track = _track(net_code=1, x1=0, y1=10, x2=20, y2=10, width_mm=2.0)
    board_gnd_only = _board(width_mm=20, height_mm=20, tracks=[gnd_track])
    out = _cmd(board_gnd_only).add_gnd_stitching_vias(
        {
            "strategies": ["grid"],
            "spacing": 5.0,
            "edgeMargin": 0.5,
            "dryRun": True,
        }
    )
    # No non-GND obstacles → identical to empty-board layout (16 vias)
    assert len(out["placed"]) == 16


@pytest.mark.unit
def test_around_refs_densifies_near_footprint():
    fp = _footprint("U1", 10.0, 10.0)
    board = _board(width_mm=30, height_mm=30, footprints=[fp])
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["around_refs"],
            "densifyRefs": ["U1"],
            "densifyRadius": 2,
            "spacing": 2.0,
            "edgeMargin": 0.5,
            "dryRun": True,
        }
    )
    assert out["success"]
    # 5x5 candidate field around U1 = 25 vias if all clear
    assert out["summary"]["placed_count"] == 25
    # All placements should be within 2*2.0mm of U1's centre
    for p in out["placed"]:
        assert abs(p["x"] - 10.0) <= 4.0 + 0.001
        assert abs(p["y"] - 10.0) <= 4.0 + 0.001


@pytest.mark.unit
def test_in_zones_filter_rejects_candidates_outside_zone(monkeypatch):
    """When in_zones strategy is selected, only candidates inside a GND
    zone's HitTestFilledArea are placed."""
    # Patch pcbnew.VECTOR2I to return a real SimpleNamespace so the
    # zone's HitTestFilledArea side_effect can read pt.x as an int.
    monkeypatch.setattr(
        pcbnew,
        "VECTOR2I",
        lambda x, y: SimpleNamespace(x=x, y=y),
    )

    # Build a zone whose HitTestFilledArea reports True only for the LEFT
    # half of the board (x < 10mm).
    zone = MagicMock()
    zone.GetNetCode.return_value = 1
    zone.GetLayer.return_value = 0

    def _hit(layer, pt, tol):
        return pt.x < _mm(10)

    zone.HitTestFilledArea.side_effect = _hit
    # Defensive fallback: also give the zone a bbox in case the API
    # variant gets used instead.
    zone.GetBoundingBox.return_value = _bbox(0, 0, 10, 20)

    board = _board(width_mm=20, height_mm=20, zones=[zone])
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["in_zones"],
            "spacing": 5.0,
            "edgeMargin": 0.5,
            "dryRun": True,
        }
    )
    assert out["success"], out
    # Only candidates with x < 10mm should be placed → {0.5, 5.5} -> 2 columns × 4 rows = 8
    assert all(p["x"] < 10 for p in out["placed"])
    assert out["summary"]["placed_count"] == 8
    assert out["summary"]["skipped_by_zone_membership"] > 0


@pytest.mark.unit
def test_dry_run_does_not_modify_board():
    board = _board(width_mm=20, height_mm=20)
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["grid"],
            "spacing": 5.0,
            "dryRun": True,
        }
    )
    assert out["success"]
    assert out["summary"]["dry_run"] is True
    # No vias added: board.Add not called
    board.Add.assert_not_called()


@pytest.mark.unit
def test_actual_run_writes_vias_to_board(monkeypatch):
    # The board is a mock, so the via must be one too: under real pcbnew,
    # pcbnew.PCB_VIA(<mock board>) is a real SWIG constructor fed a mock.
    monkeypatch.setattr(pcbnew, "PCB_VIA", MagicMock(name="PCB_VIA"))
    board = _board(width_mm=20, height_mm=20)
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["grid"],
            "spacing": 5.0,
            "dryRun": False,
        }
    )
    assert out["success"]
    # Should have called board.Add once per placed via
    assert board.Add.call_count == out["summary"]["placed_count"]


@pytest.mark.unit
def test_max_vias_caps_total_placements():
    board = _board(width_mm=40, height_mm=40)
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["grid"],
            "spacing": 5.0,
            "edgeMargin": 0.5,
            "maxVias": 5,
            "dryRun": True,
        }
    )
    assert out["summary"]["placed_count"] == 5


@pytest.mark.unit
def test_intra_call_clump_prevention():
    """Two passes' worth of candidates near each other should NOT clump."""
    fp1 = _footprint("U1", 10.0, 10.0)
    fp2 = _footprint("U2", 10.5, 10.0)  # very close to U1
    board = _board(width_mm=30, height_mm=30, footprints=[fp1, fp2])
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["around_refs"],
            "densifyRefs": ["U1", "U2"],
            "densifyRadius": 1,
            "spacing": 0.5,  # ridiculously tight: forces self-collision
            "viaSize": 0.6,
            "clearance": 0.2,
            "edgeMargin": 0.5,
            "dryRun": True,
        }
    )
    placed = out["placed"]
    # Each pair must respect viaSize + clearance separation
    min_centre = 0.6 + 0.2  # 0.8mm
    for i in range(len(placed)):
        for j in range(i + 1, len(placed)):
            dx = placed[i]["x"] - placed[j]["x"]
            dy = placed[i]["y"] - placed[j]["y"]
            d = (dx * dx + dy * dy) ** 0.5
            assert d >= min_centre - 1e-3, (
                f"vias clumped: ({placed[i]['x']},{placed[i]['y']}) and "
                f"({placed[j]['x']},{placed[j]['y']}) distance={d:.3f}mm"
            )


@pytest.mark.unit
def test_invalid_via_geometry_rejected():
    board = _board()
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "viaSize": 0.4,
            "viaDrill": 0.4,  # equal to size — invalid
        }
    )
    assert out["success"] is False
    assert "Invalid via geometry" in out["message"]


@pytest.mark.unit
def test_unknown_strategy_rejected():
    board = _board()
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["random_walk"],
        }
    )
    assert out["success"] is False
    assert "Unknown strategy" in out["message"]


@pytest.mark.unit
def test_missing_gnd_net_returns_clear_error():
    board = _board(gnd_name="NOT_GND", gnd_code=1)
    # The build above creates a single net called NOT_GND, no GND.
    # auto-detect should fail.
    out = _cmd(board).add_gnd_stitching_vias({})
    assert out["success"] is False
    assert "No GND net detected" in out["message"]


@pytest.mark.unit
def test_no_board_returns_clear_error():
    cc = RoutingCommands.__new__(RoutingCommands)
    cc.board = None
    out = cc.add_gnd_stitching_vias({})
    assert out["success"] is False
    assert "No board" in out["message"]


@pytest.mark.unit
def test_named_gnd_net_used_when_specified():
    board = _board(
        gnd_name="VSS",
        gnd_code=7,
        extra_nets={1: "GND"},  # also has a GND net
    )
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "gndNet": "VSS",
            "strategies": ["grid"],
            "spacing": 10,
            "edgeMargin": 5,
            "dryRun": True,
        }
    )
    assert out["success"]
    assert out["summary"]["gnd_net"] == "VSS"


# ---------------------------------------------------------------------------
# Direct tests for the geometry helper
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_point_to_segment_distance_endpoint():
    # Point exactly at one endpoint -> distance 0
    d = _point_to_segment_distance_nm(0, 0, 0, 0, 100, 0)
    assert d == 0


@pytest.mark.unit
def test_point_to_segment_distance_perpendicular():
    # Point above the midpoint of a horizontal segment
    d = _point_to_segment_distance_nm(50, 100, 0, 0, 100, 0)
    assert d == pytest.approx(100)


@pytest.mark.unit
def test_point_to_segment_distance_beyond_endpoint():
    # Point well past one endpoint -> distance to that endpoint
    d = _point_to_segment_distance_nm(200, 0, 0, 0, 100, 0)
    assert d == pytest.approx(100)


@pytest.mark.unit
def test_point_to_segment_distance_zero_length_segment():
    # Degenerate segment (start == end) -> distance to that point
    d = _point_to_segment_distance_nm(3, 4, 0, 0, 0, 0)
    assert d == pytest.approx(5)


# ---------------------------------------------------------------------------
# #192 — PCB_ARC obstacles
# ---------------------------------------------------------------------------


def _arc(net_code, cx, cy, radius_mm, start_deg, end_deg, width_mm=0.5):
    """A PCB_ARC on the given net, centred at (cx, cy).

    Mirrors _track/_via: the routing code checks item class by GetClass()
    string, not isinstance, so the double just sets GetClass.
    """
    import math as _math

    def _pt(deg):
        rad = _math.radians(deg)
        return _vector(cx + radius_mm * _math.cos(rad), cy + radius_mm * _math.sin(rad))

    a = MagicMock()
    a.GetNetCode.return_value = net_code
    a.GetClass.return_value = "PCB_ARC"
    a.GetStart.return_value = _pt(start_deg)
    a.GetEnd.return_value = _pt(end_deg)
    a.GetMid.return_value = _pt((start_deg + end_deg) / 2.0)
    a.GetCenter.return_value = _vector(cx, cy)
    a.GetWidth.return_value = _mm(width_mm)
    return a


@pytest.mark.unit
def test_arc_polyline_circumscribes_the_arc():
    """Sampled points sit ON or just OUTSIDE the true arc, never inside.

    Chords between points taken exactly on the arc sag inward, which
    under-states the obstacle — the same defect as #192, just smaller. The
    sampling radius is inflated so the chain circumscribes instead.
    """
    from commands.routing import _arc_polyline_points

    arc = _arc(net_code=2, cx=10, cy=10, radius_mm=5, start_deg=0, end_deg=90)
    pts = _arc_polyline_points(arc)

    assert len(pts) >= 3, "an arc must be sampled into a chord chain"
    cx, cy, r = _mm(10), _mm(10), _mm(5)
    for x, y in pts:
        dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        assert dist >= r - 1, f"sampled point ({x},{y}) cuts inside the arc"
        assert dist < r * 1.02, f"sampled point ({x},{y}) is unreasonably far outside"


@pytest.mark.unit
def test_chord_chain_never_understates_distance_to_the_arc():
    """For points all around the arc, the chain must never report a point as
    FURTHER away than the true arc is — that is what lets a via through."""
    import math as _math

    from commands.routing import _arc_polyline_points

    arc = _arc(net_code=2, cx=10, cy=10, radius_mm=5, start_deg=0, end_deg=90)
    pts = _arc_polyline_points(arc)
    cx, cy, r = _mm(10), _mm(10), _mm(5)

    for deg in range(0, 91, 3):
        rad = _math.radians(deg)
        # A probe point 0.4mm outside the arc, i.e. within a via envelope.
        probe_r = r + _mm(0.4)
        px = int(cx + probe_r * _math.cos(rad))
        py = int(cy + probe_r * _math.sin(rad))
        true_dist = probe_r - r
        chain_dist = min(
            _point_to_segment_distance_nm(px, py, p1[0], p1[1], p2[0], p2[1])
            for p1, p2 in zip(pts, pts[1:])
        )
        assert chain_dist <= true_dist + 1, (
            f"at {deg} deg the chain reports {chain_dist} nm but the arc is "
            f"only {true_dist} nm away — a via here would slip through"
        )


@pytest.mark.unit
def test_straight_track_is_not_treated_as_an_arc():
    from commands.routing import _arc_polyline_points

    assert _arc_polyline_points(_track(net_code=2, x1=0, y1=0, x2=10, y2=0)) == []
    assert _arc_polyline_points(_via(net_code=2, x=5, y=5)) == []


@pytest.mark.unit
def test_via_inside_the_arc_bulge_is_blocked():
    """The #192 bug: an arc recorded as its chord under-estimates the region it
    occupies, so a via between chord and arc passed the clearance check and
    could short the trace.

    The arc below spans 0deg->90deg at radius 5mm about (10,10). Its chord runs
    from (15,10) to (10,15); the arc's midpoint is ~1.46mm outside that chord,
    which is far beyond the ~0.75mm via+track+clearance envelope.
    """
    import math as _math

    from commands.routing import _arc_polyline_points

    arc = _arc(net_code=2, cx=10, cy=10, radius_mm=5, start_deg=0, end_deg=90)

    # A point sitting exactly on the arc's midpoint — on the copper.
    mid_x = _mm(10 + 5 * _math.cos(_math.radians(45)))
    mid_y = _mm(10 + 5 * _math.sin(_math.radians(45)))

    # Old behaviour: distance to the straight chord.
    s, e = arc.GetStart(), arc.GetEnd()
    chord_dist = _point_to_segment_distance_nm(mid_x, mid_y, s.x, s.y, e.x, e.y)

    # New behaviour: distance to the nearest sampled chord.
    pts = _arc_polyline_points(arc)
    chain_dist = min(
        _point_to_segment_distance_nm(mid_x, mid_y, p1[0], p1[1], p2[0], p2[1])
        for p1, p2 in zip(pts, pts[1:])
    )

    assert chord_dist > _mm(1.0), "fixture should put the bulge well outside the chord"
    assert chain_dist < _mm(0.05), "a point on the arc must be ~zero distance from the chain"
    assert chain_dist < chord_dist, "the chord chain must be tighter than the chord"


@pytest.mark.unit
def test_arc_blocks_more_grid_points_than_its_chord_would():
    """End-to-end: the same board with an arc must place no MORE vias than one
    where that arc is (incorrectly) modelled as its chord."""
    arc = _arc(net_code=2, cx=10, cy=10, radius_mm=6, start_deg=180, end_deg=360, width_mm=0.5)
    with_arc = _cmd(_board(width_mm=20, height_mm=20, tracks=[arc])).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 2.0, "edgeMargin": 0.5, "dryRun": True}
    )
    clear = _cmd(_board(width_mm=20, height_mm=20)).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 2.0, "edgeMargin": 0.5, "dryRun": True}
    )

    assert len(with_arc["placed"]) < len(clear["placed"]), "the arc must block some grid points"

    # No placed via may sit on the arc itself.
    import math as _math

    for p in with_arc["placed"]:
        r = _math.hypot(p["x"] - 10, p["y"] - 10)
        on_arc_angle = 180 <= (_math.degrees(_math.atan2(p["y"] - 10, p["x"] - 10)) % 360) <= 360
        if on_arc_angle:
            assert abs(r - 6) >= 0.7, f"via at ({p['x']},{p['y']}) sits on the arc (r={r:.2f})"


@pytest.mark.unit
def test_arc_on_gnd_does_not_block():
    """GND-net arcs are obstacles we may touch, same as GND tracks."""
    gnd_arc = _arc(net_code=1, cx=10, cy=10, radius_mm=6, start_deg=180, end_deg=360)
    out = _cmd(_board(width_mm=20, height_mm=20, tracks=[gnd_arc])).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 2.0, "edgeMargin": 0.5, "dryRun": True}
    )
    clear = _cmd(_board(width_mm=20, height_mm=20)).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 2.0, "edgeMargin": 0.5, "dryRun": True}
    )
    assert len(out["placed"]) == len(clear["placed"])


@pytest.mark.unit
def test_via_next_to_a_rectangular_pad_corner_is_refused():
    """A square pad's corners stick out past a circle of half its side.

    The candidate at (11.07, 11.07) is 1.51 mm from the centre of a 2 x 2 mm pad,
    outside the old max(w, h)/2 + via radius + clearance circle (1.5 mm), but only
    0.1 mm from the pad corner at (11, 11): its copper would overlap the pad.
    """
    pad = _pad(net_code=2, x=10, y=10, size_x_mm=2.0, size_y_mm=2.0)
    fp = _footprint("U1", 10, 10, pads=[pad])
    board = _board(width_mm=20, height_mm=20, footprints=[fp])
    out = _cmd(board).add_gnd_stitching_vias(
        {
            "strategies": ["around_refs"],
            "densifyRefs": ["U1"],
            "densifyRadius": 1,
            "spacing": 1.07,
            "viaSize": 0.6,
            "clearance": 0.2,
            "dryRun": True,
        }
    )
    assert out["success"], out
    corners = [
        p for p in out["placed"] if abs(p["x"] - 11.07) < 1e-6 and abs(p["y"] - 11.07) < 1e-6
    ]
    assert corners == [], out["placed"]


def _rect_outline(width_mm, height_mm, corner_radius_mm=0.0, arc_steps=16):
    """Edge.Cuts outline as pcbnew returns it: closed chain of segments in nm.

    With a corner radius the four corners are polygonised quarter circles.
    """
    import math

    w, h, r = _mm(width_mm), _mm(height_mm), _mm(corner_radius_mm)
    pts = []
    if r == 0:
        pts = [(0, 0), (w, 0), (w, h), (0, h)]
    else:
        corners = [(w - r, r, -90), (w - r, h - r, 0), (r, h - r, 90), (r, r, 180)]
        for cx, cy, start in corners:
            for k in range(arc_steps + 1):
                a = math.radians(start + 90 * k / arc_steps)
                pts.append((int(round(cx + r * math.cos(a))), int(round(cy + r * math.sin(a)))))
    return [(x1, y1, x2, y2) for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1])]


@pytest.mark.unit
def test_full_rectangular_outline_keeps_the_outer_grid_row(monkeypatch):
    """With the real outline the bbox and outline guards must agree.

    The bbox guard used to put via centres edgeMargin from the edge while the
    outline guard wanted edgeMargin + via radius, so every via in the first row
    and column was dropped on a real board (16 -> 9 on a 20 x 20 mm board).
    """
    import commands.routing as routing

    monkeypatch.setattr(routing, "_board_outline_segments", lambda board: _rect_outline(20, 20))
    board = _board(width_mm=20, height_mm=20)
    out = _cmd(board).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 5.0, "edgeMargin": 0.5, "viaSize": 0.6, "dryRun": True}
    )
    assert out["success"], out
    assert len(out["placed"]) == 16, out["placed"]
    xs = sorted({p["x"] for p in out["placed"]})
    assert xs[0] == pytest.approx(0.8)  # copper 0.5 mm from the edge


@pytest.mark.unit
def test_via_stays_clear_of_a_rounded_board_corner(monkeypatch):
    """The bbox guard alone puts a via into a rounded corner of the outline."""
    import math

    import commands.routing as routing

    monkeypatch.setattr(
        routing, "_board_outline_segments", lambda board: _rect_outline(20, 20, corner_radius_mm=3)
    )
    board = _board(width_mm=20, height_mm=20)
    out = _cmd(board).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 5.0, "edgeMargin": 0.5, "viaSize": 0.6, "dryRun": True}
    )
    assert out["success"], out
    placed = {(p["x"], p["y"]) for p in out["placed"]}
    # (0.8, 0.8) is 3.11 mm from the arc centre (3, 3), so past the 3 mm rounding.
    assert (0.8, 0.8) not in placed
    # Along the straight edges the copper sits exactly edgeMargin from the outline.
    assert (5.8, 0.8) in placed and (0.8, 5.8) in placed
    assert len(placed) == 16 - 1
    for x, y in placed:
        if x < 3 and y < 3:  # only the top-left grid corner falls in a rounded corner
            assert 3.0 - math.hypot(x - 3, y - 3) >= 0.5 + 0.3 - 1e-3


@pytest.mark.unit
def test_stitching_vias_are_free_so_kicad_keeps_their_net(monkeypatch):
    """A via with no track gets the net of the zone fill it sits in unless it is free.

    Placed into the existing fill of an inner +12V plane, a GND stitching via was
    renamed to +12V by KiCad's connectivity on the next save.
    """
    made = []

    class _Via:
        def __init__(self, board):
            self.free = None
            made.append(self)

        def SetPosition(self, p):
            pass

        def SetWidth(self, w):
            pass

        def SetDrill(self, d):
            pass

        def SetLayerPair(self, a, b):
            pass

        def SetNet(self, n):
            self.net = n

        def SetIsFree(self, f):
            self.free = f

    monkeypatch.setattr(pcbnew, "PCB_VIA", _Via, raising=False)
    board = _board(width_mm=20, height_mm=20)
    out = _cmd(board).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 5.0, "edgeMargin": 0.5}
    )
    assert out["success"], out
    assert made and all(v.free is True for v in made)


@pytest.mark.unit
def test_no_stitching_via_in_a_keepout_that_forbids_vias(monkeypatch):
    """A rule area with 'no vias' (module or antenna keep-out) must stay empty."""
    monkeypatch.setattr(pcbnew, "VECTOR2I", lambda x, y: SimpleNamespace(x=x, y=y))

    class _Outline:
        def Collide(self, pt, margin=0):
            return pt.x < _mm(10) + margin

    keepout = MagicMock()
    keepout.GetNetCode.return_value = 0
    keepout.GetIsRuleArea.return_value = True
    keepout.GetDoNotAllowVias.return_value = True
    keepout.Outline.return_value = _Outline()
    board = _board(width_mm=20, height_mm=20, zones=[keepout])
    out = _cmd(board).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 5.0, "edgeMargin": 0.5, "viaSize": 0.6, "dryRun": True}
    )
    assert out["success"], out
    xs = {p["x"] for p in out["placed"]}
    assert xs and min(xs) > 10 + 0.3 - 1e-6, xs


@pytest.mark.unit
def test_no_stitching_via_in_a_footprint_keepout(monkeypatch):
    """A module's own keep-out lives in FOOTPRINT.Zones(), not BOARD.Zones().

    KiCad's RF_Module:ESP-12E carries such a rule area with (vias not_allowed).
    """
    monkeypatch.setattr(pcbnew, "VECTOR2I", lambda x, y: SimpleNamespace(x=x, y=y))

    class _Outline:
        def Collide(self, pt, margin=0):
            return pt.x < _mm(10) + margin

    keepout = MagicMock()
    keepout.GetNetCode.return_value = 0
    keepout.GetIsRuleArea.return_value = True
    keepout.GetDoNotAllowVias.return_value = True
    keepout.Outline.return_value = _Outline()
    module = _footprint("U1", 5, 5, zones=[keepout])
    board = _board(width_mm=20, height_mm=20, footprints=[module])
    out = _cmd(board).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 5.0, "edgeMargin": 0.5, "viaSize": 0.6, "dryRun": True}
    )
    assert out["success"], out
    xs = {p["x"] for p in out["placed"]}
    assert xs and min(xs) > 10 + 0.3 - 1e-6, xs


class _FakeChain:
    def __init__(self, pts):
        self._segs = [
            SimpleNamespace(A=SimpleNamespace(x=a[0], y=a[1]), B=SimpleNamespace(x=b[0], y=b[1]))
            for a, b in zip(pts, pts[1:] + pts[:1])
        ]

    def SegmentCount(self):
        return len(self._segs)

    def CSegment(self, k):
        return self._segs[k]


class _FakePolySet:
    """Just enough of SHAPE_POLY_SET for _board_outline_segments."""

    outlines = []  # list of (outline_pts, [hole_pts, ...])

    def OutlineCount(self):
        return len(self.outlines)

    def Outline(self, i):
        return _FakeChain(self.outlines[i][0])

    def HoleCount(self, i):
        return len(self.outlines[i][1])

    def Hole(self, i, h):
        return _FakeChain(self.outlines[i][1][h])


@pytest.mark.unit
def test_board_outline_segments_reads_outline_and_holes(monkeypatch):
    import commands.routing as routing

    square = [(0, 0), (100, 0), (100, 100), (0, 100)]
    slot = [(40, 40), (60, 40), (60, 60)]
    monkeypatch.setattr(_FakePolySet, "outlines", [(square, [slot])])
    monkeypatch.setattr(pcbnew, "SHAPE_POLY_SET", _FakePolySet, raising=False)
    board = MagicMock()
    calls = []

    def _outlines(poly, *args):
        calls.append(args)
        return True

    board.GetBoardPolygonOutlines.side_effect = _outlines
    segs = routing._board_outline_segments(board)
    assert calls == [(False,)]
    assert len(segs) == 4 + 3
    assert (0, 0, 100, 0) in segs and (0, 100, 0, 0) in segs
    assert (60, 60, 40, 40) in segs


@pytest.mark.unit
def test_board_outline_segments_falls_back_for_kicad_8(monkeypatch):
    """KiCad 8's second parameter is an OUTLINE_ERROR_HANDLER*: False raises TypeError."""
    import commands.routing as routing

    monkeypatch.setattr(_FakePolySet, "outlines", [([(0, 0), (10, 0), (10, 10)], [])])
    monkeypatch.setattr(pcbnew, "SHAPE_POLY_SET", _FakePolySet, raising=False)
    board = MagicMock()
    calls = []

    def _outlines(poly, *args):
        calls.append(args)
        if args:
            raise TypeError("argument 3 of type 'OUTLINE_ERROR_HANDLER *'")
        return True

    board.GetBoardPolygonOutlines.side_effect = _outlines
    assert len(routing._board_outline_segments(board)) == 3
    assert calls == [(False,), ()]


@pytest.mark.unit
def test_board_outline_segments_empty_when_outline_fails(monkeypatch):
    import commands.routing as routing

    monkeypatch.setattr(pcbnew, "SHAPE_POLY_SET", _FakePolySet, raising=False)
    board = MagicMock()
    board.GetBoardPolygonOutlines.return_value = False
    assert routing._board_outline_segments(board) == []


@pytest.mark.unit
def test_no_stitching_via_on_top_of_an_existing_gnd_via():
    """A GND via is no copper obstacle, but its drill is: a new via keeps the board's
    hole-to-hole minimum from it (two drills at one spot were placed before)."""
    args = {"strategies": ["grid"], "spacing": 5.0, "edgeMargin": 0.5, "dryRun": True}
    free = _cmd(_board(width_mm=20, height_mm=20)).add_gnd_stitching_vias(args)["placed"]
    first = free[0]
    board = _board(width_mm=20, height_mm=20, other_vias=[_via(1, first["x"], first["y"])])
    board.GetDesignSettings.return_value.m_HoleToHoleMin = _mm(0.25)
    placed = _cmd(board).add_gnd_stitching_vias(args)["placed"]
    assert {(p["x"], p["y"]) for p in placed} == {(p["x"], p["y"]) for p in free} - {
        (first["x"], first["y"])
    }
