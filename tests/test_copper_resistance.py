"""analyze_copper_resistance / check_track_widths.

The solver (``utils.copper_resistance``) is checked against closed-form
resistances of synthetic copper; the pcbnew glue against a mocked board; and,
with ``KICAD_USE_REAL_PCBNEW=1``, against a board built in real pcbnew.
"""

import math
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))

# exc_type=ImportError: on Windows an earlier test may have put KiCad's bundled
# site-packages first on sys.path, and under another Python version its numpy
# raises ImportError (not ModuleNotFoundError), which importorskip would let
# through and abort collection of the whole suite.
np = pytest.importorskip("numpy", exc_type=ImportError)
pytest.importorskip("scipy", exc_type=ImportError)

from utils.copper_resistance import (  # noqa: E402
    RHO_CU,
    Barrel,
    CopperModel,
    CopperModelError,
    Grid,
    rasterise,
)

T35 = 35e-6


def rect(x0, y0, x1, y1):
    return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]


def strip_r(length_mm, width_mm, t=T35):
    return RHO_CU * length_mm * 1e-3 / (width_mm * 1e-3 * t)


def end_electrodes(model, layer="F.Cu", x0=0.0, x1=10.0, w=1.0):
    a = model.electrode([(layer, rect(x0, 0, x0 + 0.1, w))])
    b = model.electrode([(layer, rect(x1 - 0.1, 0, x1, w))])
    return a, b


# --- solver ------------------------------------------------------------------ #


@pytest.mark.unit
def test_strip_matches_rho_l_over_wt():
    """10 mm x 1 mm of 35 um copper: rho L / (w t) = 4.91 mOhm."""
    model = CopperModel(["F.Cu"], [T35], [], {"F.Cu": [rect(0, 0, 10, 1)]})
    a, b = end_electrodes(model)
    solved = model.resistance(a, b)
    assert solved["connected"] and solved["layersUsed"] == ["F.Cu"]
    assert solved["resistance"] == pytest.approx(strip_r(10, 1), rel=0.03)
    assert strip_r(10, 1) == pytest.approx(4.914e-3, rel=1e-3)
    # electrodes are the end cells, whose centres are 9.9 mm apart: exact on the grid
    assert solved["resistance"] == pytest.approx(strip_r(9.9, 1), rel=1e-6)


@pytest.mark.unit
def test_two_parallel_strips_halve_it():
    shapes = {"F.Cu": [rect(0, 0, 10, 1)], "B.Cu": [rect(0, 0, 10, 1)]}
    model = CopperModel(["F.Cu", "B.Cu"], [T35, T35], [1.5e-3], shapes)
    a = model.electrode([("F.Cu", rect(0, 0, 0.1, 1)), ("B.Cu", rect(0, 0, 0.1, 1))])
    b = model.electrode([("F.Cu", rect(9.9, 0, 10, 1)), ("B.Cu", rect(9.9, 0, 10, 1))])
    single = strip_r(9.9, 1)
    assert model.resistance(a, b)["resistance"] == pytest.approx(single / 2, rel=1e-6)


@pytest.mark.unit
def test_thicker_copper_and_wider_track_scale_as_expected():
    thick = CopperModel(["F.Cu"], [70e-6], [], {"F.Cu": [rect(0, 0, 10, 2)]})
    a, b = end_electrodes(thick, w=2)
    assert thick.resistance(a, b)["resistance"] == pytest.approx(strip_r(9.9, 2, 70e-6), rel=1e-6)


@pytest.mark.unit
def test_a_via_joins_two_layers():
    """F.Cu 0-5.5 mm and B.Cu 4.5-10 mm, one via in the overlap: two strips and a barrel."""
    shapes = {"F.Cu": [rect(0, 0, 5.5, 1)], "B.Cu": [rect(4.5, 0, 10, 1)]}
    gap = 1.5e-3
    drill = 0.3
    model = CopperModel(["F.Cu", "B.Cu"], [T35, T35], [gap], shapes, [Barrel(5.0, 0.5, drill)])
    a = model.electrode([("F.Cu", rect(0, 0, 0.1, 1))])
    b = model.electrode([("B.Cu", rect(9.9, 0, 10, 1))])
    solved = model.resistance(a, b)
    barrel = RHO_CU * gap / (math.pi * drill * 1e-3 * 25e-6)
    lower = strip_r(4.95, 1) * 2 + barrel  # current spread over the full width
    assert solved["connected"] and solved["layersUsed"] == ["F.Cu", "B.Cu"]
    assert model.barrel_links == 1
    # A via touches one cell: the spreading from that cell into the 1 mm strip adds
    # a little, so the result sits slightly above the 1-D estimate.
    assert lower < solved["resistance"] < lower * 1.25


@pytest.mark.unit
def test_without_the_via_the_pads_are_not_connected():
    shapes = {"F.Cu": [rect(0, 0, 5.5, 1)], "B.Cu": [rect(4.5, 0, 10, 1)]}
    model = CopperModel(["F.Cu", "B.Cu"], [T35, T35], [1.5e-3], shapes)
    a = model.electrode([("F.Cu", rect(0, 0, 0.1, 1))])
    b = model.electrode([("B.Cu", rect(9.9, 0, 10, 1))])
    solved = model.resistance(a, b)
    assert solved["connected"] is False and math.isinf(solved["resistance"])


@pytest.mark.unit
def test_a_barrel_skips_a_layer_without_copper_there():
    """A through via on three layers with no inner copper joins top to bottom
    across both gaps in series."""
    shapes = {"F.Cu": [rect(0, 0, 5.5, 1)], "In1.Cu": [], "B.Cu": [rect(4.5, 0, 10, 1)]}
    model = CopperModel(
        ["F.Cu", "In1.Cu", "B.Cu"],
        [T35, T35, T35],
        [0.2e-3, 1.2e-3],
        shapes,
        [Barrel(5.0, 0.5, 0.3)],
    )
    a = model.electrode([("F.Cu", rect(0, 0, 0.1, 1))])
    b = model.electrode([("B.Cu", rect(9.9, 0, 10, 1))])
    assert model.resistance(a, b)["connected"] is True


@pytest.mark.unit
def test_rasterise_honours_holes_and_cell_centres():
    grid = Grid(0.0, 0.0, 10, 10, 1.0)
    square_with_hole = [
        [(0, 0), (10, 0), (10, 10), (0, 10)],
        [(3, 3), (7, 3), (7, 7), (3, 7)],
    ]
    mask = rasterise([square_with_hole], grid)
    assert mask.sum() == 100 - 16
    assert not mask[5, 5] and mask[0, 0]
    # a triangle: a cell is in when its centre is
    tri = rasterise([[[(0, 0), (10, 0), (0, 10)]]], grid)
    assert tri.sum() == 45


@pytest.mark.unit
def test_pad_smaller_than_a_cell_falls_back_to_the_cell_under_its_centre():
    model = CopperModel(["F.Cu"], [T35], [], {"F.Cu": [rect(0, 0, 10, 1)]})
    tiny = model.electrode([("F.Cu", rect(5.01, 0.51, 5.04, 0.54))], centre=(5.025, 0.525))
    assert len(tiny) == 1
    nothing = model.electrode([("F.Cu", rect(5.01, 0.51, 5.04, 0.54))])
    assert len(nothing) == 0


@pytest.mark.unit
def test_bad_models_are_refused():
    with pytest.raises(CopperModelError, match="no copper"):
        CopperModel(["F.Cu"], [T35], [], {"F.Cu": []})
    with pytest.raises(CopperModelError, match="larger cell size"):
        CopperModel(["F.Cu"], [T35], [], {"F.Cu": [rect(0, 0, 10, 1)]}, max_cells=100)
    model = CopperModel(["F.Cu"], [T35], [], {"F.Cu": [rect(0, 0, 10, 1)]})
    a, _ = end_electrodes(model)
    with pytest.raises(CopperModelError, match="share"):
        model.resistance(a, a)


# --- pcbnew glue with a mocked board ---------------------------------------- #


class FakePoly:
    """Just enough SHAPE_POLY_SET: one outline per appended rectangle (nm)."""

    def __init__(self, rects=()):
        self.rects = list(rects)

    def OutlineCount(self):
        return len(self.rects)

    def Outline(self, i):
        x0, y0, x1, y1 = self.rects[i]
        pts = [SimpleNamespace(x=x, y=y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        return SimpleNamespace(PointCount=lambda: 4, CPoint=lambda k: pts[k])

    def HoleCount(self, i):
        return 0


def _nm(mm):
    return int(round(mm * 1e6))


def _shape_item(net, layers, box_mm, **extra):
    """A track or pad: draws box_mm on each of its layers."""
    box = tuple(_nm(v) for v in box_mm)

    def transform(poly, layer, *_):
        if layer in layers:
            poly.rects.append(box)

    fields = dict(
        GetNetname=lambda: net,
        TransformShapeToPolygon=transform,
        IsOnLayer=lambda layer: layer in layers,
        Type=lambda: "TRACK",
        GetLayer=lambda: layers[0],
        GetWidth=lambda: min(box[2] - box[0], box[3] - box[1]),
    )
    fields.update(extra)
    return SimpleNamespace(**fields)


def _via(net, x, y, drill=0.3):
    item = _shape_item(net, [0, 2], (x - 0.3, y - 0.3, x + 0.3, y + 0.3))
    item.Type = lambda: "VIA"
    item.GetPosition = lambda: SimpleNamespace(x=_nm(x), y=_nm(y))
    item.GetDrillValue = lambda: _nm(drill)
    item.TopLayer = lambda: 0
    item.BottomLayer = lambda: 2
    return item


def _pad(net, number, box_mm, layers=(0,)):
    cx = (box_mm[0] + box_mm[2]) / 2
    cy = (box_mm[1] + box_mm[3]) / 2
    return _shape_item(
        net,
        list(layers),
        box_mm,
        GetNumber=lambda: number,
        GetPosition=lambda: SimpleNamespace(x=_nm(cx), y=_nm(cy)),
        GetAttribute=lambda: "SMD",
    )


def _board(tracks, footprints, nets, path="", zones=()):
    names = {0: "F.Cu", 2: "B.Cu"}
    items = [SimpleNamespace(GetNetname=lambda n=n: n) for n in [""] + nets]
    netinfo = SimpleNamespace(GetNetCount=lambda: len(items), GetNetItem=lambda k: items[k])
    return SimpleNamespace(
        GetEnabledLayers=lambda: SimpleNamespace(CuStack=lambda: [0, 2]),
        GetStandardLayerName=lambda i: names[i],
        GetLayerName=lambda i: names[i],
        GetFileName=lambda: path,
        GetNetInfo=lambda: netinfo,
        GetTracks=lambda: tracks,
        GetFootprints=lambda: footprints,
        Zones=lambda: list(zones),
        GetDesignSettings=lambda: SimpleNamespace(GetBoardThickness=lambda: _nm(1.6) * 1000),
    )


def _fp(ref, pads):
    return SimpleNamespace(GetReference=lambda: ref, Pads=lambda: pads)


@pytest.fixture
def fake_pcbnew(monkeypatch):
    from commands import analysis_geom, copper_resistance

    monkeypatch.setattr(copper_resistance.pcbnew, "SHAPE_POLY_SET", FakePoly)
    monkeypatch.setattr(copper_resistance.pcbnew, "PAD_ATTRIB_PTH", "PTH")
    monkeypatch.setattr(analysis_geom.pcbnew, "PCB_VIA_T", "VIA")
    return copper_resistance


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_handler_solves_a_strip_between_two_pads(fake_pcbnew):
    track = _shape_item("/PWR", [0], (0, 0, 10, 1))
    track.GetWidth = lambda: _nm(1)
    pads = [_pad("/PWR", "1", (0, 0, 0.5, 1)), _pad("/PWR", "2", (9.5, 0, 10, 1))]
    board = _board([track], [_fp("J1", pads[:1]), _fp("J2", pads[1:])], ["/PWR"])
    result = fake_pcbnew.CopperResistanceCommands(board).analyze_copper_resistance(
        {"net": "PWR", "pairs": [["J1.1", "J2.2"]], "current": 2.0}
    )
    assert result["success"], result
    assert result["net"] == "/PWR"  # root-sheet net found from the bare name
    pair = result["pairs"][0]
    # electrodes are the 0.5 mm pads, so 9.0 mm of strip between their inner edges
    # (cell centres 9.1 mm apart)
    expected = strip_r(9.1, 1) * 1e3
    assert pair["resistanceMilliohm"] == pytest.approx(expected, rel=0.01)
    assert pair["dropMv"] == pytest.approx(expected * 2, rel=0.01)
    assert pair["lossMw"] == pytest.approx(expected * 4, rel=0.01)
    assert pair["layersUsed"] == ["F.Cu"]
    # no stack-up in a board file: defaults, said so
    assert "no usable stack-up" in " ".join(result["warnings"])


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_handler_joins_layers_through_a_via_and_reports_open_pairs(fake_pcbnew):
    top = _shape_item("N", [0], (0, 0, 5.5, 1))
    bottom = _shape_item("N", [2], (4.5, 0, 10, 1))
    island = _shape_item("N", [0], (20, 0, 22, 1))
    pads = [
        _pad("N", "1", (0, 0, 0.5, 1)),
        _pad("N", "2", (9.5, 0, 10, 1), layers=(2,)),
        _pad("N", "3", (21.5, 0, 22, 1)),
    ]
    board = _board([top, bottom, island, _via("N", 5.0, 0.5)], [_fp("U1", pads)], ["N"])
    cmd = fake_pcbnew.CopperResistanceCommands(board)
    result = cmd.analyze_copper_resistance(
        {"net": "N", "pairs": [["U1.1", "U1.2"], ["U1.1", "U1.3"], ["U1.1", "U9.1"]]}
    )
    assert result["success"], result
    joined, island_pair, unknown = result["pairs"]
    assert joined["connected"] and joined["layersUsed"] == ["F.Cu", "B.Cu"]
    assert joined["resistanceMilliohm"] > strip_r(9.1, 1) * 1e3
    assert island_pair["connected"] is False and island_pair["resistanceMilliohm"] is None
    assert "not a pad of net N" in unknown["error"]
    text = " ".join(result["warnings"])
    assert "U1.1 and U1.3 are not connected" in text
    assert result["barrels"] == 1


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_an_automatically_named_net_is_found_by_one_of_its_pads(fake_pcbnew):
    net = "Net-(D1-K)"
    track = _shape_item(net, [0], (0, 0, 10, 1))
    pads = [_pad(net, "1", (0, 0, 0.5, 1)), _pad(net, "2", (9.5, 0, 10, 1))]
    board = _board([track], [_fp("D1", pads[:1]), _fp("R7", pads[1:])], [net])
    cmd = fake_pcbnew.CopperResistanceCommands(board)
    result = cmd.analyze_copper_resistance({"net": "D1.1", "pairs": [["D1.1", "R7.2"]]})
    assert result["success"], result
    assert result["net"] == net and result["netRequested"] == "D1.1"
    assert result["pairs"][0]["connected"] is True
    track.GetWidth = lambda: _nm(1)
    widths = cmd.check_track_widths({"nets": ["R7.2"]})
    assert [n["net"] for n in widths["nets"]] == [net]
    missing = cmd.analyze_copper_resistance({"net": "D9.1", "pairs": [["D1.1", "R7.2"]]})
    assert missing["success"] is False and "REF.PAD" in missing["errorDetails"]


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_handler_refuses_bad_input(fake_pcbnew):
    board = _board([], [], ["N"])
    cmd = fake_pcbnew.CopperResistanceCommands(board)
    assert cmd.analyze_copper_resistance({"pairs": [["A.1", "B.1"]]})["success"] is False
    assert (
        "not found"
        in cmd.analyze_copper_resistance({"net": "NOPE", "pairs": [["A.1", "B.1"]]})["message"]
    )
    assert (
        "REF.PAD"
        in cmd.analyze_copper_resistance({"net": "N", "pairs": [["A1", "B"]]})["errorDetails"]
    )
    assert (
        "no copper"
        in cmd.analyze_copper_resistance({"net": "N", "pairs": [["A.1", "B.1"]]})["errorDetails"]
    )
    assert fake_pcbnew.CopperResistanceCommands(None).check_track_widths({})["success"] is False


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_copper_override_changes_the_layer_thickness(fake_pcbnew):
    track = _shape_item("N", [0], (0, 0, 10, 1))
    pads = [_pad("N", "1", (0, 0, 0.5, 1)), _pad("N", "2", (9.5, 0, 10, 1))]
    board = _board([track], [_fp("R1", pads)], ["N"])
    cmd = fake_pcbnew.CopperResistanceCommands(board)
    base = cmd.analyze_copper_resistance({"net": "N", "pairs": [["R1.1", "R1.2"]]})
    thick = cmd.analyze_copper_resistance(
        {"net": "N", "pairs": [["R1.1", "R1.2"]], "copperUm": {"F.Cu": 70}}
    )
    r0 = base["pairs"][0]["resistanceMilliohm"]
    assert thick["pairs"][0]["resistanceMilliohm"] == pytest.approx(r0 / 2, rel=1e-6)
    bad = cmd.analyze_copper_resistance(
        {"net": "N", "pairs": [["R1.1", "R1.2"]], "copperUm": {"In7.Cu": 70}}
    )
    assert bad["success"] is False and "In7.Cu" in bad["errorDetails"]


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_check_track_widths_flags_nets_with_two_widths(fake_pcbnew):
    def track(net, width):
        t = _shape_item(net, [0], (0, 0, 1, 1))
        t.GetWidth = lambda: _nm(width)
        return t

    tracks = [track("/VIN", 1.0), track("/VIN", 0.5), track("GND", 0.5), _via("GND", 1, 1)]
    board = _board(tracks, [], ["/VIN", "GND"])
    cmd = fake_pcbnew.CopperResistanceCommands(board)
    result = cmd.check_track_widths({})
    assert result["success"] and result["multipleWidthNets"] == ["/VIN"]
    by_net = {n["net"]: n for n in result["nets"]}
    assert by_net["/VIN"]["widths"] == [0.5, 1.0] and by_net["/VIN"]["trackCount"] == 2
    assert by_net["GND"]["multipleWidths"] is False and by_net["GND"]["trackCount"] == 1
    only = cmd.check_track_widths({"nets": ["VIN"], "onlyMultiple": True})
    assert [n["net"] for n in only["nets"]] == ["/VIN"]
    assert "warnings" not in only


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_check_track_widths_warns_about_names_that_match_no_net(fake_pcbnew):
    t = _shape_item("GND", [0], (0, 0, 1, 1))
    t.GetWidth = lambda: _nm(0.5)
    cmd = fake_pcbnew.CopperResistanceCommands(_board([t], [], ["GND"]))
    result = cmd.check_track_widths({"nets": ["GND", "GDN"]})
    assert result["success"]
    assert [n["net"] for n in result["nets"]] == ["GND"]
    assert result["warnings"] == ["no board net matches GDN"]


def _strip_board():
    track = _shape_item("N", [0], (0, 0, 10, 1))
    pads = [_pad("N", "1", (0, 0, 0.5, 1)), _pad("N", "2", (9.5, 0, 10, 1))]
    return _board([track], [_fp("R1", pads)], ["N"])


@pytest.mark.unit
@pytest.mark.stub_pcbnew
@pytest.mark.parametrize(
    "extra,match",
    [
        ({"platingUm": -25}, "platingUm"),
        ({"platingUm": 0}, "platingUm"),
        ({"platingUm": float("nan")}, "platingUm"),
        ({"cellMm": 0}, "cellMm"),
        ({"cellMm": float("inf")}, "cellMm"),
        ({"cellMm": "0.1"}, "cellMm"),
        ({"copperUm": {"F.Cu": -35}}, "copperUm"),
        ({"copperUm": {"F.Cu": 0}}, "copperUm"),
        ({"copperUm": {"F.Cu": float("nan")}}, "copperUm"),
        ({"copperUm": [35]}, "copperUm"),
        ({"current": -1}, "current"),
        ({"current": float("inf")}, "current"),
        ({"current": True}, "current"),
        ({"tempC": -300}, "tempC"),
        ({"tempC": float("nan")}, "tempC"),
    ],
)
def test_numbers_are_checked_in_python_too(fake_pcbnew, extra, match):
    cmd = fake_pcbnew.CopperResistanceCommands(_strip_board())
    result = cmd.analyze_copper_resistance({"net": "N", "pairs": [["R1.1", "R1.2"]], **extra})
    assert result["success"] is False
    assert result["message"] == "Invalid parameter"
    assert match in result["errorDetails"]


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_temperature_scales_the_resistance_by_copper_alpha(fake_pcbnew):
    cmd = fake_pcbnew.CopperResistanceCommands(_strip_board())
    args = {"net": "N", "pairs": [["R1.1", "R1.2"]], "current": 1.0}
    base = cmd.analyze_copper_resistance(args)
    warm = cmd.analyze_copper_resistance({**args, "tempC": 70})
    assert base["tempC"] == 20 and warm["tempC"] == 70
    r20 = base["pairs"][0]["resistanceMilliohm"]
    factor = 1 + 0.00393 * 50  # about +20 % at 70 C
    assert warm["pairs"][0]["resistanceMilliohm"] == pytest.approx(r20 * factor, rel=1e-4)
    assert warm["pairs"][0]["dropMv"] == pytest.approx(r20 * factor, rel=1e-3)
    assert "70 C" in warm["basis"]


@pytest.mark.unit
def test_pairs_share_one_factorisation_and_match_single_solves(monkeypatch):
    from utils import copper_resistance as cr

    shapes = {"F.Cu": [rect(0, 0, 10, 1), rect(4.5, 0, 5.5, 6)]}
    model = CopperModel(["F.Cu"], [T35], [], shapes)
    pads = {
        "A": model.electrode([("F.Cu", rect(0, 0, 0.5, 1))]),
        "B": model.electrode([("F.Cu", rect(9.5, 0, 10, 1))]),
        "C": model.electrode([("F.Cu", rect(4.5, 5.5, 5.5, 6))]),
    }
    calls = []
    real = cr._solve
    monkeypatch.setattr(cr, "_solve", lambda A, rhs: calls.append(rhs.shape) or real(A, rhs))
    ab, ac, bc = model.solve_pairs(pads, [("A", "B"), ("A", "C"), ("B", "C")])
    assert len(calls) == 1 and calls[0][1] == 3  # one factorisation, three solves
    # a pair's result does not depend on the other pairs asked for
    (ab_alone,) = model.solve_pairs(pads, [("A", "B")])
    assert ab["resistance"] == pytest.approx(ab_alone["resistance"], rel=1e-9)
    # A and B are symmetric about the stub to C
    assert ac["resistance"] == pytest.approx(bc["resistance"], rel=1e-6)
    # the stub widens the strip where it joins, so a little under the bare strip
    assert strip_r(8.1, 1) < ab["resistance"] < strip_r(9.1, 1)


@pytest.mark.unit
def test_one_bad_pair_does_not_fail_the_others():
    model = CopperModel(["F.Cu"], [T35], [], {"F.Cu": [rect(0, 0, 10, 1)]})
    pads = {
        "A": model.electrode([("F.Cu", rect(0, 0, 0.5, 1))]),
        "A2": model.electrode([("F.Cu", rect(0.3, 0, 0.8, 1))]),  # overlaps A
        "B": model.electrode([("F.Cu", rect(9.5, 0, 10, 1))]),
        "E": np.zeros(0, dtype=np.int64),
    }
    same, overlap, empty, good = model.solve_pairs(
        pads, [("A", "A"), ("A2", "A"), ("A", "E"), ("A2", "B")]
    )
    assert same["error"] == "the same pad twice"
    assert "share copper cells" in overlap["error"]
    assert "no copper cells under E" in empty["error"]
    assert good["connected"] is True and good["resistance"] > 0


@pytest.mark.unit
def test_too_many_cells_names_a_cell_size_that_fits():
    with pytest.raises(CopperModelError, match=r"about 0\.\d+ mm fits"):
        CopperModel(["F.Cu"], [T35], [], {"F.Cu": [rect(0, 0, 10, 1)]}, max_cells=100)


def _diagonal_board():
    """Two pads joined only by a 0.12 mm track that falls between 0.2 mm cell centres."""
    thin = _shape_item("N", [0], (0.5, 0.36, 9.5, 0.48))
    pads = [_pad("N", "1", (0, 0, 0.5, 1)), _pad("N", "2", (9.5, 0, 10, 1))]
    for k, pad in enumerate(pads):
        pad.m_Uuid = SimpleNamespace(AsString=lambda k=k: f"pad-{k}")
    board = _board([thin], [_fp("R1", pads)], ["N"])
    return board, pads


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_a_path_lost_to_the_grid_is_not_reported_as_open(fake_pcbnew):
    board, pads = _diagonal_board()
    board.BuildConnectivity = lambda: None
    board.GetConnectivity = lambda: SimpleNamespace(GetConnectedItems=lambda item: pads)
    cmd = fake_pcbnew.CopperResistanceCommands(board)
    result = cmd.analyze_copper_resistance({"net": "N", "pairs": [["R1.1", "R1.2"]], "cellMm": 0.2})
    assert result["success"], result
    pair = result["pairs"][0]
    assert pair["connected"] is True and pair["resolutionLimited"] is True
    assert pair["resistanceMilliohm"] is None and pair["cellMm"] == 0.2
    assert "KiCad connects R1.1 and R1.2" in pair["error"] and "0.08" in pair["error"]
    text = " ".join(result["warnings"])
    assert "narrowest track of N is 0.12 mm" in text
    assert "not connected" not in text
    # at a cell size that resolves the track it solves
    fine = cmd.analyze_copper_resistance({"net": "N", "pairs": [["R1.1", "R1.2"]], "cellMm": 0.04})
    assert fine["pairs"][0]["connected"] is True
    assert fine["pairs"][0]["resistanceMilliohm"] > 0
    assert "narrowest track" not in " ".join(fine.get("warnings", []))


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_an_open_that_kicad_agrees_with_says_so(fake_pcbnew):
    board, pads = _diagonal_board()
    board.BuildConnectivity = lambda: None
    board.GetConnectivity = lambda: SimpleNamespace(GetConnectedItems=lambda item: [item])
    result = fake_pcbnew.CopperResistanceCommands(board).analyze_copper_resistance(
        {"net": "N", "pairs": [["R1.1", "R1.2"]], "cellMm": 0.2}
    )
    pair = result["pairs"][0]
    assert pair["connected"] is False and "resolutionLimited" not in pair
    assert "KiCad's connectivity agrees" in " ".join(result["warnings"])


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_unfilled_zones_are_named(fake_pcbnew):
    zone = SimpleNamespace(
        GetNetname=lambda: "N",
        GetIsRuleArea=lambda: False,
        IsOnLayer=lambda layer: layer == 2,
        HasFilledPolysForLayer=lambda layer: False,
        GetZoneName=lambda: "GND pour",
    )
    track = _shape_item("N", [0], (0, 0, 10, 1))
    pads = [_pad("N", "1", (0, 0, 0.5, 1)), _pad("N", "2", (9.5, 0, 10, 1))]
    board = _board([track], [_fp("R1", pads)], ["N"], zones=[zone])
    result = fake_pcbnew.CopperResistanceCommands(board).analyze_copper_resistance(
        {"net": "N", "pairs": [["R1.1", "R1.2"]]}
    )
    assert result["pairs"][0]["connected"] is True
    text = " ".join(result["warnings"])
    assert "GND pour on B.Cu" in text and "refill_zones" in text


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_handler_keeps_good_pairs_next_to_bad_ones(fake_pcbnew):
    cmd = fake_pcbnew.CopperResistanceCommands(_strip_board())
    result = cmd.analyze_copper_resistance(
        {"net": "N", "pairs": [["R1.1", "R1.1"], ["R1.1", "R1.2"]]}
    )
    assert result["success"], result
    same, good = result["pairs"]
    assert same["error"] == "the same pad twice"
    assert good["resistanceMilliohm"] > 0 and good["cellMm"] == 0.1
    assert "coarser cells usually read high" in result["accuracy"]


@pytest.mark.unit
@pytest.mark.stub_pcbnew
def test_check_track_widths_takes_one_name_as_a_string(fake_pcbnew):
    t = _shape_item("GND", [0], (0, 0, 1, 1))
    cmd = fake_pcbnew.CopperResistanceCommands(_board([t], [], ["GND", "G"]))
    result = cmd.check_track_widths({"nets": "GND"})
    assert result["success"] and [n["net"] for n in result["nets"]] == ["GND"]
    assert "warnings" not in result  # not "G", "N", "D" one letter at a time
    bad = cmd.check_track_widths({"nets": 5})
    assert bad["success"] is False and "list of net names" in bad["errorDetails"]


# --- real pcbnew -------------------------------------------------------------- #


@pytest.mark.integration
@pytest.mark.real_pcbnew
def test_real_board_strip_between_two_smd_pads(tmp_path):
    """A 10 mm x 1 mm F.Cu track between two 1 x 1 mm SMD pads on a real board."""
    if os.environ.get("KICAD_USE_REAL_PCBNEW") != "1":
        pytest.skip("needs KICAD_USE_REAL_PCBNEW=1")
    import pcbnew
    from commands.copper_resistance import CopperResistanceCommands

    board = pcbnew.BOARD()
    board.Add(pcbnew.NETINFO_ITEM(board, "/PWR"))
    net = board.FindNet("/PWR")
    for ref, x in (("J1", 0.0), ("J2", 10.0)):
        fp = pcbnew.FOOTPRINT(board)
        fp.SetReference(ref)
        pad = pcbnew.PAD(fp)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetShape(pcbnew.PAD_SHAPE_RECT)
        pad.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(1), pcbnew.FromMM(1)))
        pad.SetLayerSet(pad.SMDMask())
        pad.SetNumber("1")
        fp.Add(pad)
        fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), 0))
        board.Add(fp)
        pad.SetNet(net)
    t = pcbnew.PCB_TRACK(board)
    t.SetLayer(pcbnew.F_Cu)
    t.SetStart(pcbnew.VECTOR2I(0, 0))
    t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(10), 0))
    t.SetWidth(pcbnew.FromMM(1))
    t.SetNet(net)
    board.Add(t)
    result = CopperResistanceCommands(board).analyze_copper_resistance(
        {"net": "PWR", "pairs": [["J1.1", "J2.1"]], "cellMm": 0.05}
    )
    assert result["success"], result
    # 9 mm of 1 mm strip between the pad edges; the round track ends under the pads
    # are inside the equipotential electrodes
    r = result["pairs"][0]["resistanceMilliohm"]
    assert r == pytest.approx(strip_r(9.0, 1) * 1e3, rel=0.03)
