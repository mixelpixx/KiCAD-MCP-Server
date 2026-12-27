"""import_svg_logo reads path data as the SVG specification defines it.

Covers compact arc flags, arcs that end where they start, smooth curves, subpaths
that continue after z and numbers that wrongly follow z. Each valid case pairs a path
with the same shape written out in full, so the expected points come from the plain
C, Q and spaced-flag A forms and from an explicit M.

Path data grammar: https://www.w3.org/TR/SVG2/paths.html#PathDataBNF
Arcs that are left out: https://www.w3.org/TR/SVG2/paths.html#ArcOutOfRangeParameters
Reflected control points: https://www.w3.org/TR/SVG2/paths.html#ReflectedControlPoints
Subpath after a closepath: https://www.w3.org/TR/SVG2/paths.html#PathDataClosePathCommand
"""

import re
import sys
from pathlib import Path
from typing import Any, List, Tuple

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.svg_import import (  # noqa: E402
    _parse_path_tokens,
    _tokenize_path,
    import_svg_to_pcb,
)

pytestmark = pytest.mark.unit


def _subpaths(d: str) -> List[List[Tuple[float, float]]]:
    return _parse_path_tokens(_tokenize_path(d))


class _LimitedTokens(List[str]):
    """Fails the test instead of hanging it if the parser stops moving forward."""

    reads_left = 1000

    def __getitem__(self, index: Any) -> Any:
        self.reads_left -= 1
        assert self.reads_left > 0, "the parser keeps reading without moving forward"
        return super().__getitem__(index)


def _assert_same_shape(d: str, written_out: str) -> None:
    actual, expected = _subpaths(d), _subpaths(written_out)
    assert [len(p) for p in actual] == [len(p) for p in expected]
    for actual_points, expected_points in zip(actual, expected):
        for point, expected_point in zip(actual_points, expected_points):
            assert point == pytest.approx(expected_point)


@pytest.mark.parametrize(
    "d, written_out",
    [
        pytest.param("M2 8a6 6 0 0112 0z", "M2 8a6 6 0 0 1 12 0z", id="both-flags-joined-to-x"),
        pytest.param("M2 8A6 6 0 0114 8z", "M2 8A6 6 0 0 1 14 8z", id="absolute"),
        pytest.param("M2 8a6 6 0 01-1 5z", "M2 8a6 6 0 0 1 -1 5z", id="signed-x"),
        pytest.param("M2 8a6 6 0 10.5.5z", "M2 8a6 6 0 1 0 .5 .5z", id="decimals-without-zero"),
        pytest.param("M2 8a6 6 0 0 112 0z", "M2 8a6 6 0 0 1 12 0z", id="only-sweep-joined"),
        pytest.param("M2 8a6 6 0 0,112,0z", "M2 8a6 6 0 0 1 12 0z", id="comma-between-flags"),
        pytest.param("M2 8a6 6 0 011e1 0z", "M2 8a6 6 0 0 1 10 0z", id="exponent-in-x"),
        pytest.param(
            "M2 8a6 6 0 0112 0 6 6 0 01-12 0z",
            "M2 8a6 6 0 0 1 12 0a6 6 0 0 1 -12 0z",
            id="second-arc-without-a-letter",
        ),
        pytest.param(
            "M2 8a6 6 0 0112 0l1 10a3 3 0 11-2 0z",
            "M2 8a6 6 0 0 1 12 0l1 10a3 3 0 1 1 -2 0z",
            id="arc-after-another-command",
        ),
    ],
)
def test_compact_arc_flags(d: str, written_out: str) -> None:
    _assert_same_shape(d, written_out)


@pytest.mark.parametrize("flags", ["2 1", "0 -1", "0 z"])
def test_invalid_arc_flag_is_refused(flags: str) -> None:
    with pytest.raises(ValueError, match="arc flag"):
        _subpaths(f"M2 8a6 6 0 {flags} 12 0z")


@pytest.mark.parametrize(
    "d, written_out",
    [
        pytest.param(
            "M0 0C0 10 10 10 10 0S20 -10 20 0", "M0 0C0 10 10 10 10 0C10 -10 20 -10 20 0", id="C-S"
        ),
        pytest.param(
            "M1 1c0 10 10 10 10 0s10 -10 10 0", "M1 1c0 10 10 10 10 0c0 -10 10 -10 10 0", id="c-s"
        ),
        pytest.param(
            "M0 0C0 10 10 10 10 0S20 -10 20 0S30 5 30 0",
            "M0 0C0 10 10 10 10 0C10 -10 20 -10 20 0C20 10 30 5 30 0",
            id="C-S-S",
        ),
        pytest.param(
            "M0 0C0 10 10 10 10 0S20 -10 20 0 30 5 30 0",
            "M0 0C0 10 10 10 10 0C10 -10 20 -10 20 0C20 10 30 5 30 0",
            id="C-S-without-second-letter",
        ),
        pytest.param("M0 0Q5 10 10 0T20 0", "M0 0Q5 10 10 0Q15 -10 20 0", id="Q-T"),
        pytest.param("M1 1q5 10 10 0t10 0", "M1 1q5 10 10 0q5 -10 10 0", id="q-t"),
        pytest.param(
            "M0 0Q5 10 10 0T20 0T30 0", "M0 0Q5 10 10 0Q15 -10 20 0Q25 10 30 0", id="Q-T-T"
        ),
        pytest.param(
            "M0 0Q5 10 10 0T20 0 30 0",
            "M0 0Q5 10 10 0Q15 -10 20 0Q25 10 30 0",
            id="Q-T-without-second-letter",
        ),
    ],
)
def test_smooth_curve_reflects_the_previous_control_point(d: str, written_out: str) -> None:
    _assert_same_shape(d, written_out)


@pytest.mark.parametrize(
    "before",
    [
        pytest.param("M10 0", id="M"),
        pytest.param("M0 0C0 10 10 10 10 5L10 0", id="C-L"),
        pytest.param("M0 0C0 10 10 10 10 5M10 0", id="C-M"),
        pytest.param("M0 0Q5 10 10 5V0", id="Q-V"),
        pytest.param("M0 0C0 10 10 10 10 5A5 5 0 0 1 10 0", id="C-A"),
        pytest.param("M10 0C0 10 10 10 10 5z", id="C-z"),
    ],
)
def test_smooth_curve_after_another_command_starts_at_the_current_point(before: str) -> None:
    """Only a curve of the same degree directly before S or T supplies a control point."""
    _assert_same_shape(f"{before}S20 -10 20 0", f"{before}C10 0 20 -10 20 0")
    _assert_same_shape(f"{before}T20 0", f"{before}Q10 0 20 0")


def test_smooth_curve_ignores_a_control_point_of_the_other_degree() -> None:
    _assert_same_shape("M0 0Q5 10 10 0S20 -10 20 0", "M0 0Q5 10 10 0C10 0 20 -10 20 0")
    _assert_same_shape("M0 0C0 10 10 10 10 0T20 0", "M0 0C0 10 10 10 10 0Q10 0 20 0")


@pytest.mark.parametrize(
    "drawing",
    [
        pytest.param("L-5 5V-5", id="L"),
        pytest.param("l-5 5v-10", id="l"),
        pytest.param("H-5V5", id="H"),
        pytest.param("h-5v5", id="h"),
        pytest.param("V-5H5", id="V"),
        pytest.param("v-5h5", id="v"),
        pytest.param("C0 5 -5 5 -5 0", id="C"),
        pytest.param("c0 5 -5 5 -5 0", id="c"),
        pytest.param("S-5 5 -5 0", id="S"),
        pytest.param("s-5 5 -5 0", id="s"),
        pytest.param("Q-3 5 -5 0", id="Q"),
        pytest.param("q-3 5 -5 0", id="q"),
        pytest.param("T-5 0", id="T"),
        pytest.param("t-5 0", id="t"),
        pytest.param("A5 5 0 0 1 -5 0", id="A"),
        pytest.param("a5 5 0 0 1 -5 0", id="a"),
        pytest.param("L-5 5", id="single-line"),
        pytest.param("L-5 5V0z", id="closed-again"),
    ],
)
def test_subpath_after_z_begins_at_the_previous_start(drawing: str) -> None:
    """Without an M after z, the next subpath starts where the closed one did."""
    _assert_same_shape(f"M1 2h10v10z{drawing}", f"M1 2h10v10zM1 2{drawing}")


def test_every_subpath_after_z_begins_at_the_same_start() -> None:
    _assert_same_shape("M1 2h9v9zh-9v9zv-9h9", "M1 2h9v9zM1 2h-9v9zM1 2v-9h9")
    _assert_same_shape("M1 2h9v9zm3 3h9v9zh-9v9", "M1 2h9v9zM4 5h9v9zM4 5h-9v9")


@pytest.mark.parametrize("ending", ["z", "zz", "zM5 5", "zm5 5"])
def test_z_without_drawing_after_it_adds_no_subpath(ending: str) -> None:
    assert _subpaths(f"M1 2h10v10{ending}") == [[(1, 2), (11, 2), (11, 12), (1, 2)]]


@pytest.mark.parametrize(
    "d, number",
    [
        pytest.param("M0 0L1 1z5 5", "5", id="z"),
        pytest.param("M0 0L1 1Z5 5", "5", id="Z"),
        pytest.param("M0 0L1 1z-.5", "-.5", id="signed-decimal"),
        pytest.param("M0 0L1 1z,5 5", "5", id="after-a-comma"),
        pytest.param("M0 0L1 1zz5 5", "5", id="second-z"),
        pytest.param("M0 0L1 1z5 5L9 9", "5", id="command-after-the-number"),
        pytest.param("z5", "5", id="nothing-drawn"),
    ],
)
def test_number_after_z_is_refused(d: str, number: str) -> None:
    """z takes no numbers, so only a command letter can follow it."""
    with pytest.raises(ValueError, match=f"expected a command after z at '{number}'"):
        _parse_path_tokens(_LimitedTokens(_tokenize_path(d)))


@pytest.mark.parametrize(
    "d, without_the_arc",
    [
        pytest.param("M1 2h9a5 5 0 0 1 0 0v9z", "M1 2h9v9z", id="relative"),
        pytest.param("M1 2h9A5 5 0 0 1 10 2v9z", "M1 2h9v9z", id="absolute"),
        pytest.param("M1 2h9a5 3 30 1 0 0 0v9z", "M1 2h9v9z", id="large-rotated-ellipse"),
        pytest.param("M1 2h9a-5 5 0 0 1 0 0v9z", "M1 2h9v9z", id="negative-radius"),
        pytest.param(
            "M1 2h9a5 5 0 0 1 0 0 5 5 0 0 1 4 4v9z",
            "M1 2h9a5 5 0 0 1 4 4v9z",
            id="another-arc-without-a-letter",
        ),
        pytest.param("M1 2h9v9za5 5 0 0 1 0 0h-9v9", "M1 2h9v9zh-9v9", id="after-z"),
        pytest.param("M1 2h9v9zM5 5a5 5 0 0 1 0 0", "M1 2h9v9zM5 5", id="alone-in-its-subpath"),
    ],
)
def test_arc_that_ends_where_it_starts_is_left_out(d: str, without_the_arc: str) -> None:
    _assert_same_shape(d, without_the_arc)


def test_joined_numbers_outside_arcs_are_unchanged() -> None:
    assert _subpaths("M.5.5L1e1-2.5.5.25zm1 1l1 0") == [
        [(0.5, 0.5), (10.0, -2.5), (0.5, 0.25), (0.5, 0.5)],
        [(1.5, 1.5), (2.5, 1.5)],
    ]


def test_import_writes_a_logo_with_compact_flags_and_a_smooth_curve(tmp_path: Path) -> None:
    svg = tmp_path / "logo.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        '<path d="M2 8a6 6 0 0112 0z"/><path d="M2 8Q5 18 8 8T14 8z"/></svg>',
        encoding="utf-8",
    )
    pcb = tmp_path / "board.kicad_pcb"
    pcb.write_text("(kicad_pcb\n)\n", encoding="utf-8")

    result = import_svg_to_pcb(str(pcb), str(svg), x_mm=0, y_mm=0, width_mm=12)

    assert result["success"] is True, result
    assert result["polygon_count"] == 2
    ys = [float(y) for y in re.findall(r"\(xy \S+ (\S+)\)", pcb.read_text(encoding="utf-8"))]
    # The arc reaches 6 above the baseline. Q bulges 5 below it and T mirrors that above.
    assert min(ys) == pytest.approx(0)
    assert max(ys) == pytest.approx(11)
    assert result["logo_height_mm"] == pytest.approx(11)
