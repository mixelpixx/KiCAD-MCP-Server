"""Placement regression tests using board coordinates in millimetres."""

import math
import subprocess
import sys
from pathlib import Path

import pytest
from commands.placement_optimizer import Footprint, Pad, PlacementOptimizer


def part(ref, x, y, nets, *, locked=False):
    ic = len(nets) == 3
    w, h = (2, 2) if ic else (1, 0.5)
    offsets = [(-1, 0), (1, 0), (0, 0.5)] if ic else [(-0.5, 0), (0.5, 0)]
    pads = tuple(Pad(net, x + dx, y + dy) for net, (dx, dy) in zip(nets, offsets))
    return Footprint(ref, x, y, 0, (x - w, y - h, x + w, y + h), pads, locked)


def _two_converters_board():
    return [
        part("U1", 10, 20, ["VBAT", "U1_FB", "GND"]),
        part("U2", 50, 20, ["VBAT", "U2_FB", "GND"]),
        part("R1", 48, 5, ["U1_FB", "GND"]),
        part("C1", 52, 5, ["VBAT", "GND"]),
        part("R2", 12, 35, ["U2_FB", "GND"]),
        part("C2", 8, 35, ["VBAT", "GND"]),
    ]


def optimize(params, footprints=None, apply=None):
    if footprints is None:
        footprints = _two_converters_board()
    return PlacementOptimizer().optimize_placement(params, footprints, (0, 0, 60, 40), apply)


def test_solver_runs_without_board_libraries():
    # A normal pytest import can accidentally rely on conftest's pcbnew stub.
    subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            """
import sys
from commands.placement_optimizer import Footprint, Pad, PlacementOptimizer
parts = [
    Footprint("A", 1, 1, 0, (0,0,2,2), (Pad("N",1,1),)),
    Footprint("B", 20, 1, 0, (19,0,21,2), (Pad("N",20,1),)),
]
result = PlacementOptimizer().optimize_placement({}, parts, (0,0,30,30))
assert result["success"] and result["score"]["hpwl_after_mm"] < 19
assert "pcbnew" not in sys.modules and "kipy" not in sys.modules
""",
        ],
        cwd=Path(__file__).resolve().parents[1] / "python",
        check=True,
    )


def test_fewer_than_two_movable_returns_error():
    res = optimize({"refs": ["R1"]})
    assert res["success"] is False
    assert "optimize" in res["message"].lower()


def test_optimize_shortens_wire_length_without_overlaps():
    res = optimize({"iterations": 300, "apply": False})
    assert res["success"] is True
    s = res["score"]
    # Baseline from the original six-part optimizer fixture.
    assert (s["hpwl_before_mm"], s["hpwl_after_mm"]) == (254.0, 25.71)
    assert s["hpwl_after_mm"] < s["hpwl_before_mm"]
    assert s["overlaps_after"] == 0
    # passives migrate next to their IC
    u1 = res["proposals"].get("U1", [10, 20, 0])
    r1 = res["proposals"]["R1"]
    assert math.hypot(r1[0] - u1[0], r1[1] - u1[1]) < 20


def test_dry_run_does_not_move_parts():
    footprints = _two_converters_board()
    before = tuple(footprints)

    def fail(_):
        pytest.fail("unexpected apply")

    result = optimize({"iterations": 100}, footprints, fail)
    assert result["success"] and not result["applied"]
    assert tuple(footprints) == before


def test_scoped_bounds_limits_movers_and_stays_in_box():
    res = optimize(
        {
            "refs": ["R1", "C1"],
            "bounds": {"x1": 13, "y1": 15, "x2": 20, "y2": 25, "unit": "mm"},
            "iterations": 300,
        }
    )
    assert set(res["proposals"]) == {"R1", "C1"}
    for r in ("R1", "C1"):
        x, y, angle = res["proposals"][r]
        w, h = (1, 0.5) if angle % 180 == 0 else (0.5, 1)
        assert 13 + w <= x <= 20 - w and 15 + h <= y <= 25 - h


def test_deterministic_across_runs():
    a = optimize({"iterations": 200})
    b = optimize({"iterations": 200})
    assert a["proposals"] == b["proposals"]


@pytest.mark.parametrize(
    "x, y, deg, expected",
    [
        # Hand-computed with KiCad's RotatePoint (Y down, positive = CCW on screen).
        (20, 0, 90, (0, -20)),
        (20, 0, 180, (-20, 0)),
        (20, 0, 270, (0, 20)),
        (0, 20, 90, (20, 0)),
    ],
)
def test_opt_rot_matches_kicad_rotate_point(x, y, deg, expected):
    assert PlacementOptimizer._opt_rot(x, y, deg) == pytest.approx(expected, abs=1e-9)


def test_rotate_pass_turns_pad_toward_partner_above():
    # R1's net-1 pad sits at local (+1, 0). The locked partner's net-1 pad is
    # straight above R1 (smaller y), so KiCad's 90 degrees (pad at (10, 9))
    # is the orientation that points it at the partner; 270 points it away.
    r1 = Footprint("R1", 10, 10, 0, (9, 9, 11, 11), (Pad("SIG", 11, 10), Pad("", 9, 10)))
    u1 = Footprint("U1", 10, 0, 0, (9, -1, 11, 1), (Pad("SIG", 10, 0),), True)
    host = PlacementOptimizer()
    nodes = {fp.ref: host._opt_make_node(fp, False) for fp in (r1, u1)}
    assert nodes["R1"]["pins"] == 2
    host._opt_rotate_pass(nodes, [0, 90, 180, 270])
    assert nodes["R1"]["angle"] == 90
    assert host._opt_net_extents(nodes, exclude="U1") == {"SIG": [10, 9, 10, 9]}


def test_courtyard_offset_follows_kicad_rotation():
    # Courtyard centre 2 mm to the right of the anchor at 0 degrees ends up
    # 2 mm above it (smaller y) after KiCad rotates the part by 90 degrees.
    node = {"loff": (2.0, 0.0), "angle0": 0.0, "hw0": 3.0, "hh0": 1.0}
    PlacementOptimizer()._opt_apply_angle(node, 90)
    assert (node["cox"], node["coy"]) == pytest.approx((0.0, -2.0), abs=1e-9)
    assert (node["hw"], node["hh"]) == (1.0, 3.0)


def test_cluster_snap_aligns_rows_and_columns():
    def mk(x, y):
        return {"x": x, "y": y, "cox": 0.0, "coy": 0.0, "locked": False}

    parts = [
        mk(5.0, 10.3),
        mk(9.8, 9.7),
        mk(15.1, 10.1),
        mk(5.2, 20.2),
        mk(10.1, 19.8),
        mk(14.9, 20.3),
    ]
    PlacementOptimizer._opt_cluster_snap(parts, "y", 1.5)
    assert len(set(round(p["y"], 3) for p in parts)) == 2  # two row lines
    PlacementOptimizer._opt_cluster_snap(parts, "x", 1.5)
    assert len(set(round(p["x"], 3) for p in parts)) == 3  # three column lines


def test_resolve_outline_unit_conversion_includes_mil():
    host = PlacementOptimizer()
    mm = host._opt_resolve_outline({"x1": 0, "y1": 0, "x2": 10, "y2": 10, "unit": "mm"})
    mil = host._opt_resolve_outline({"x1": 0, "y1": 0, "x2": 1000, "y2": 1000, "unit": "mil"})
    inch = host._opt_resolve_outline({"x1": 0, "y1": 0, "x2": 1, "y2": 1, "unit": "inch"})
    assert mm == (0, 0, 10, 10)
    assert mil == (0, 0, 25.4, 25.4)  # 1000 mil = 25.4 mm
    assert inch == (0, 0, 25.4, 25.4)  # 1 inch = 25.4 mm


def test_apply_only_moves_allowed_parts():
    footprints = _two_converters_board()
    footprints[0] = part("U1", 10, 20, ["VBAT", "U1_FB", "GND"], locked=True)
    params = {"refs": ["R1", "C1", "U1", "U2"], "locked": ["U2"]}
    preview = optimize(params, footprints)
    calls = []
    result = optimize(dict(params, apply=True), footprints, calls.append)
    assert result["success"] and result["applied"]
    assert calls == [preview["proposals"]]
    assert set(calls[0]) == {"R1", "C1"}


def test_infeasible_placement_never_applies():
    result = optimize(
        {"apply": True, "bounds": dict(x1=0, y1=0, x2=4, y2=4)},
        apply=lambda _: pytest.fail("unexpected apply"),
    )
    assert not result["success"]
    assert "overlap" in result["errorDetails"]


@pytest.mark.parametrize("params", [{"grid_mm": 0}, {"margin_mm": -1}, {"apply": "false"}])
def test_invalid_input_cannot_mutate(params):
    result = optimize({"apply": True, **params}, apply=lambda _: pytest.fail("unexpected apply"))
    assert not result["success"]


def test_outline_override_and_grid_snap_keep_full_courtyards_inside():
    parts = [part("R1", 0, 0, []), part("R2", 80, 50, [])]
    result = optimize(
        {
            "board_outline": dict(x1=0, y1=0, x2=1, y2=1, unit="inch"),
            "grid_mm": 5,
            "rotate": False,
            "spread": False,
        },
        parts,
    )
    assert result["success"]
    assert result["proposals"] == {"R1": [1, 0.5, 0], "R2": [24.4, 24.9, 0]}


def test_coincident_parts_use_true_starting_hpwl():
    parts = [part("R1", 10, 10, ["net", ""]), part("R2", 10, 10, ["net", ""])]
    result = optimize({}, parts)
    assert result["success"]
    assert result["score"]["hpwl_before_mm"] == 0
    assert result["score"]["overlaps_before"] == 1
