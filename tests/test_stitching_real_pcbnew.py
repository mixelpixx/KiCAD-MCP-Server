"""add_gnd_stitching_vias against a real pcbnew BOARD.

The unit tests in test_add_gnd_stitching_vias.py run on the pcbnew stub, where
_board_outline_segments has nothing to read. These build a small board in real
pcbnew so the outline read (including the KiCad 8 fallback for
GetBoardPolygonOutlines), the edge guards and footprint keep-outs are exercised
together. Requires KICAD_USE_REAL_PCBNEW=1 under KiCad's bundled Python.
"""

import os
import sys
from pathlib import Path

import pytest

PYTHON_DIR = Path(__file__).parent.parent / "python"
sys.path.insert(0, str(PYTHON_DIR))

pytestmark = [
    pytest.mark.integration,
    pytest.mark.real_pcbnew,
]


@pytest.fixture(autouse=True)
def require_real_pcbnew() -> None:
    if os.environ.get("KICAD_USE_REAL_PCBNEW") != "1":
        pytest.skip("real pcbnew stitching test requires KICAD_USE_REAL_PCBNEW=1")


def _mm(v):
    return int(round(v * 1_000_000))


def _square_board(pcbnew, size_mm=20.0):
    board = pcbnew.BOARD()
    corners = [(0, 0), (size_mm, 0), (size_mm, size_mm), (0, size_mm)]
    for (x1, y1), (x2, y2) in zip(corners, corners[1:] + corners[:1]):
        line = pcbnew.PCB_SHAPE(board)
        line.SetShape(pcbnew.SHAPE_T_SEGMENT)
        line.SetLayer(pcbnew.Edge_Cuts)
        line.SetStart(pcbnew.VECTOR2I(_mm(x1), _mm(y1)))
        line.SetEnd(pcbnew.VECTOR2I(_mm(x2), _mm(y2)))
        board.Add(line)
    board.Add(pcbnew.NETINFO_ITEM(board, "GND"))
    return board


def _stitch(board):
    from commands.routing import RoutingCommands

    cmd = RoutingCommands.__new__(RoutingCommands)
    cmd.board = board
    out = cmd.add_gnd_stitching_vias(
        {"gndNet": "GND", "spacing": 5.0, "edgeMargin": 0.5, "viaSize": 0.6, "dryRun": True}
    )
    assert out["success"], out
    return {(p["x"], p["y"]) for p in out["placed"]}


def test_outline_segments_read_from_real_board():
    import pcbnew
    from commands.routing import _board_outline_segments

    segments = _board_outline_segments(_square_board(pcbnew))
    assert len(segments) == 4
    xs = {c for x1, _, x2, _ in segments for c in (x1, x2)}
    assert xs == {0, _mm(20)}


def test_outer_grid_row_survives_the_outline_guard():
    """Copper edgeMargin from the edge: 0.8 mm centres on a 0.6 mm via, 16 on 20 x 20 mm."""
    import pcbnew

    placed = _stitch(_square_board(pcbnew))
    assert len(placed) == 16, sorted(placed)
    assert min(x for x, _ in placed) == pytest.approx(0.8)
    assert min(y for _, y in placed) == pytest.approx(0.8)


def test_keepout_inside_a_footprint_blocks_vias():
    import pcbnew

    board = _square_board(pcbnew)
    fp = pcbnew.FOOTPRINT(board)
    fp.SetReference("U1")
    keepout = pcbnew.ZONE(fp)
    keepout.SetIsRuleArea(True)
    keepout.SetDoNotAllowVias(True)
    keepout.SetLayer(pcbnew.F_Cu)
    outline = keepout.Outline()
    outline.NewOutline()
    for x, y in [(2, 2), (18, 2), (18, 8), (2, 8)]:
        outline.Append(_mm(x), _mm(y))
    fp.Add(keepout)
    board.Add(fp)
    assert len(board.Zones()) == 0 and len(fp.Zones()) == 1

    placed = _stitch(board)
    assert not [(x, y) for x, y in placed if 2 - 0.3 < x < 18 + 0.3 and 2 - 0.3 < y < 8 + 0.3]
    assert (0.8, 5.8) in placed  # left of the keep-out
    assert len(placed) == 16 - 3  # (5.8, 5.8), (10.8, 5.8), (15.8, 5.8)


def test_verify_with_drc_takes_back_vias_a_custom_rule_forbids(tmp_path):
    """A .kicad_dru rule the geometric check does not know: DRC flags, the tool removes.

    A signal track runs along y = 9.8 mm. The geometric check keeps the grid row at
    y = 10.8 (0.575 mm copper gap > 0.2 mm), but a custom 1 mm via-to-track rule
    forbids it. The live board must keep its file name and lose exactly that row.
    """
    import shutil

    import pcbnew
    from commands.routing import RoutingCommands
    from utils.kicad_cli import resolve_kicad_cli

    if not resolve_kicad_cli():
        pytest.skip("kicad-cli not found")
    board = _square_board(pcbnew)
    sig = pcbnew.NETINFO_ITEM(board, "SIG")
    board.Add(sig)
    track = pcbnew.PCB_TRACK(board)
    track.SetStart(pcbnew.VECTOR2I(_mm(0.5), _mm(9.8)))
    track.SetEnd(pcbnew.VECTOR2I(_mm(19.5), _mm(9.8)))
    track.SetWidth(_mm(0.25))
    track.SetLayer(pcbnew.F_Cu)
    track.SetNet(sig)
    board.Add(track)
    pcb = tmp_path / "t.kicad_pcb"
    board.SetFileName(str(pcb))
    pcbnew.PCB_IO_MGR.Save(pcbnew.PCB_IO_MGR.KICAD_SEXP, str(pcb), board)
    (tmp_path / "t.kicad_pro").write_text("{}", encoding="utf-8")
    (tmp_path / "t.kicad_dru").write_text(
        "(version 1)\n"
        "(rule via_to_track (constraint clearance (min 1mm)) (condition \"A.Type == 'Via'\"))\n",
        encoding="utf-8",
    )

    cmd = RoutingCommands.__new__(RoutingCommands)
    cmd.board = board
    out = cmd.add_gnd_stitching_vias(
        {
            "gndNet": "GND",
            "spacing": 5.0,
            "edgeMargin": 0.5,
            "viaSize": 0.6,
            "viaDrill": 0.3,
            "verifyWithDrc": True,
        }
    )
    assert out["success"], out
    rejected = {(r["x"], r["y"]) for r in out["summary"]["drc_rejected"]}
    assert rejected == {(x, 10.8) for x in (0.8, 5.8, 10.8, 15.8)}, out["summary"]
    assert len(out["placed"]) == 12
    vias = [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]
    assert len(vias) == 12
    assert board.GetFileName() == str(pcb)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "t.kicad_dru",
        "t.kicad_pcb",
        "t.kicad_pro",
    ]
    shutil.rmtree(tmp_path, ignore_errors=True)
