"""Regression tests: autoroute ignored the copper-to-edge clearance along the board outline.

Freerouting clears the DSN boundary by the ordinary track clearance only, so tracks
routed along the edge of a board landed inside the copper-to-edge clearance (0.5 mm
by default) and DRC reported copper_edge_clearance. The exported DSN now insets a
convex outer boundary by the difference, as it already grew the hole keepouts.
"""

import math
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.freerouting import (  # noqa: E402
    FreeroutingCommands,
    _inset_board_boundary,
    _inset_convex_ring,
)


def _dsn(coords: str) -> str:
    return (
        "(pcb board\n  (parser)\n  (resolution um 10)\n  (unit um)\n  (structure\n"
        f"    (boundary\n      (path pcb 0  {coords})\n    )\n"
        "    (rule\n      (width 250)\n      (clearance 200)\n    )\n  )\n)\n"
    )


def _ring(text: str):
    nums = [float(v) for v in text.split("(path pcb 0")[1].split(")")[0].split()]
    return list(zip(nums[0::2], nums[1::2]))


def _rounded_rect(x1, y1, x2, y2, r, steps=8):
    """KiCad-style outline: y negated, corners as polylines, closed ring."""
    pts = []
    for cx, cy, a0 in (
        (x2 - r, y1 + r, -90),
        (x2 - r, y2 - r, 0),
        (x1 + r, y2 - r, 90),
        (x1 + r, y1 + r, 180),
    ):
        for k in range(steps + 1):
            a = math.radians(a0 + 90 * k / steps)
            pts.append((cx + r * math.cos(a), -(cy + r * math.sin(a))))
    pts.append(pts[0])
    return "  ".join(f"{x:.1f} {y:.1f}" for x, y in pts)


def test_rectangle_is_inset_on_every_side() -> None:
    rect = "0 0  100000 0  100000 -50000  0 -50000  0 0"
    pts = _ring(_inset_board_boundary(_dsn(rect), 300))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    assert min(xs) == 300 and max(xs) == 99700
    assert max(ys) == -300 and min(ys) == -49700
    assert pts[0] == pts[-1]


def test_orientation_does_not_matter() -> None:
    cw = "0 0  0 -50000  100000 -50000  100000 0  0 0"
    pts = _ring(_inset_board_boundary(_dsn(cw), 300))
    assert min(p[0] for p in pts) == 300 and max(p[0] for p in pts) == 99700


def test_rounded_outline_keeps_its_shape_inside() -> None:
    coords = _rounded_rect(100000, 100000, 260000, 190000, 2000)
    pts = _ring(_inset_board_boundary(_dsn(coords), 300))
    xs, ys = [p[0] for p in pts], [-p[1] for p in pts]
    assert abs(min(xs) - 100300) < 1 and abs(max(xs) - 259700) < 1
    assert abs(min(ys) - 100300) < 1 and abs(max(ys) - 189700) < 1


def test_concave_outline_is_untouched() -> None:
    l_shape = "0 0  100000 0  100000 -20000  20000 -20000  20000 -50000  0 -50000  0 0"
    dsn = _dsn(l_shape)
    assert _inset_board_boundary(dsn, 300) == dsn
    assert _inset_convex_ring(_ring(dsn), 300) is None


def test_no_inset_when_edge_clearance_is_not_larger() -> None:
    dsn = _dsn("0 0  100000 0  100000 -50000  0 -50000  0 0")
    assert _inset_board_boundary(dsn, 0) == dsn
    assert _inset_board_boundary(dsn, -50) == dsn


def test_apply_edge_clearance_insets_the_outline(tmp_path: Any) -> None:
    board = MagicMock()
    board.GetDesignSettings.return_value.m_CopperEdgeClearance = 500_000  # nm
    dsn = tmp_path / "board.dsn"
    dsn.write_text(_dsn("0 0  100000 0  100000 -50000  0 -50000  0 0"), encoding="utf-8")
    FreeroutingCommands(board=board)._apply_edge_clearance(str(dsn))
    pts = _ring(dsn.read_text(encoding="utf-8"))
    assert min(p[0] for p in pts) == 300  # 500 um edge clearance - 200 um track clearance


def _pad(left_nm: int, top_nm: int, right_nm: int, bottom_nm: int) -> Any:
    pad = MagicMock()
    bb = pad.GetBoundingBox.return_value
    bb.GetLeft.return_value, bb.GetTop.return_value = left_nm, top_nm
    bb.GetRight.return_value, bb.GetBottom.return_value = right_nm, bottom_nm
    return pad


def _board_with_pads(*pads: Any) -> Any:
    board = MagicMock()
    board.GetDesignSettings.return_value.m_CopperEdgeClearance = 500_000  # nm
    fp = MagicMock()
    fp.Pads.return_value = list(pads)
    board.GetFootprints.return_value = [fp]
    return board


def test_pad_inside_the_edge_band_keeps_the_outline(tmp_path: Any) -> None:
    """A pad 0.025 mm from the edge would sit outside an inset boundary.

    Freerouting 2.5 still connects such a pad, but on a 30 x 15 mm test board it then
    put the exit track and a via 0.28 mm from the edge, where the uninset boundary
    gave one 0.33 mm exit track. The outline is left unchanged when a pad is in
    the band.
    """
    original = _dsn("0 0  100000 0  100000 -50000  0 -50000  0 0")
    dsn = tmp_path / "board.dsn"
    dsn.write_text(original, encoding="utf-8")
    edge_pad = _pad(25_000, 7_100_000, 825_000, 7_900_000)  # 0603 pad at the left edge
    inner_pad = _pad(10_000_000, 10_000_000, 11_000_000, 11_000_000)
    FreeroutingCommands(board=_board_with_pads(inner_pad, edge_pad))._apply_edge_clearance(str(dsn))
    assert dsn.read_text(encoding="utf-8") == original


def test_pads_clear_of_the_band_still_get_the_inset(tmp_path: Any) -> None:
    dsn = tmp_path / "board.dsn"
    dsn.write_text(_dsn("0 0  100000 0  100000 -50000  0 -50000  0 0"), encoding="utf-8")
    inner_pad = _pad(10_000_000, 10_000_000, 11_000_000, 11_000_000)
    FreeroutingCommands(board=_board_with_pads(inner_pad))._apply_edge_clearance(str(dsn))
    pts = _ring(dsn.read_text(encoding="utf-8"))
    assert min(p[0] for p in pts) == 300
