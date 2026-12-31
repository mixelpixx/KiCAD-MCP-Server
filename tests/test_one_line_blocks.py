"""Tools that edit KiCad files as text, on files that keep a block on one line.

KiCad 7 writes a whole footprint pad on one line, and other programs do the same
with library symbols (#748). These tools collected a block line by line and only
checked its closing parenthesis from the second line on, so a one-line block took
the next line with it: moving pad 1 moved pad 2 onto the same spot, and deleting a
symbol deleted its neighbour.
"""

import sys
from pathlib import Path

import pytest
import sexpdata

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.footprint import FootprintCreator  # noqa: E402
from commands.symbol_creator import SymbolCreator  # noqa: E402

# R_0603_1608Metric from KiCad 7's own library, shortened.
PAD_1 = (
    '(pad "1" smd roundrect (at -0.825 0) (size 0.8 0.95) '
    '(layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))'
)
PAD_2 = PAD_1.replace('"1"', '"2"').replace("-0.825", "0.825")
MODEL = '(model "R_0603.wrl"\n    (offset (xyz 0 0 0))\n  )'
KICAD7 = (
    '(footprint "R_0603" (version 20221018) (generator pcbnew)\n'
    f'  (layer "F.Cu")\n  {PAD_1}\n  {PAD_2}\n  {MODEL}\n)\n'
)


def _edit(tmp_path, text, **edit):
    path = tmp_path / "R_0603.kicad_mod"
    path.write_text(text, encoding="utf-8")
    result = FootprintCreator().edit_footprint_pad(str(path), **edit)
    return result, path.read_text(encoding="utf-8")


@pytest.mark.unit
@pytest.mark.parametrize(
    "edit, old, new",
    [
        ({"size": {"w": 1.1, "h": 1.2}}, "(size 0.8 0.95)", "(size 1.1 1.2)"),
        ({"at": {"x": -0.9, "y": 0}}, "(at -0.825 0)", "(at -0.9 0 0)"),
        ({"shape": "rect"}, "smd roundrect", "smd rect"),
    ],
)
def test_editing_a_one_line_pad_leaves_the_rest_of_the_file_alone(tmp_path, edit, old, new):
    result, content = _edit(tmp_path, KICAD7, pad_number="1", **edit)

    assert result["success"] is True
    assert content == KICAD7.replace(PAD_1, PAD_1.replace(old, new))


@pytest.mark.unit
@pytest.mark.parametrize("number, pad, other", [("1", PAD_1, PAD_2), ("2", PAD_2, PAD_1)])
def test_a_drill_is_inserted_inside_a_one_line_pad(tmp_path, number, pad, other):
    result, content = _edit(tmp_path, KICAD7, pad_number=number, drill=0.3)

    assert result["success"] is True
    assert other in content and MODEL in content
    before, after = sexpdata.loads(KICAD7), sexpdata.loads(content)
    changed = [(b, a) for b, a in zip(before, after) if b != a]
    assert len(before) == len(after)
    assert changed == [(sexpdata.loads(pad), sexpdata.loads(pad[:-1] + " (drill 0.3))"))]


@pytest.mark.unit
def test_a_footprint_written_on_one_line_can_be_edited(tmp_path):
    result, content = _edit(tmp_path, f'(footprint "X" {PAD_1} {PAD_2})', pad_number="2", drill=0.3)

    assert result["success"] is True
    assert PAD_1 in content
    assert sexpdata.loads(content)[-1][-1] == [sexpdata.Symbol("drill"), 0.3]


@pytest.mark.unit
def test_every_pad_with_the_number_is_edited(tmp_path):
    thermal = PAD_2.replace('"2"', '"1"')
    text = KICAD7.replace(PAD_2, f"{thermal}\n  {PAD_2}")

    result, content = _edit(tmp_path, text, pad_number="1", size={"w": 2, "h": 2})

    assert len(result["updated"]) == 2
    assert content.count("(size 2 2)") == 2
    assert PAD_2 in content


# KiCad skips a line that starts with "#", whatever is on it.
COMMENTS = ["# 1) old parts", "  # (old", '# 3.5" jack']


@pytest.mark.unit
@pytest.mark.parametrize("comment", COMMENTS)
def test_a_comment_line_does_not_hide_a_pad(tmp_path, comment):
    text = KICAD7.replace(PAD_2, f"{PAD_2}\n{comment}\n  {PAD_1}")

    result, content = _edit(tmp_path, text, pad_number="1", size={"w": 2, "h": 2})

    assert len(result["updated"]) == 2
    assert content == text.replace(PAD_1, PAD_1.replace("(size 0.8 0.95)", "(size 2 2)"))


def _symbol(name, pin="1"):
    return (
        f'(symbol "{name}" (property "Value" "{name}" (at 0 0 0)) '
        f'(symbol "{name}_1_1" (pin passive line (at 0 0 0) (length 2.54) '
        f'(name "PA13(JTMS") (number "{pin}"))))'
    )


ONE_LINE_EACH = [_symbol("A"), _symbol("B"), _symbol("C")]
DERIVED = [_symbol("A"), '(symbol "B" (extends "A"))', '(symbol "C" (extends "A"))']
HEADER = "(kicad_symbol_lib (version 20241209)"


def _names(path):
    parsed = sexpdata.loads(path.read_text(encoding="utf-8"))
    return [c[1] for c in parsed[1:] if c[0] == sexpdata.Symbol("symbol")]


@pytest.mark.unit
@pytest.mark.parametrize("symbols", [ONE_LINE_EACH, DERIVED], ids=["plain", "derived"])
@pytest.mark.parametrize("separator", ["\n  ", "", " "], ids=["own-line", "joined", "spaced"])
@pytest.mark.parametrize("name", ["A", "B", "C"])
def test_delete_symbol_removes_that_symbol_only(tmp_path, symbols, separator, name):
    lib = tmp_path / "t.kicad_sym"
    lib.write_text(f"{HEADER}\n  {separator.join(symbols)}\n)\n", encoding="utf-8")

    result = SymbolCreator().delete_symbol(str(lib), name)

    assert result["success"] is True
    assert _names(lib) == [n for n in "ABC" if n != name]


@pytest.mark.unit
def test_overwriting_a_one_line_symbol_replaces_it(tmp_path):
    lib = tmp_path / "t.kicad_sym"
    lib.write_text(f"{HEADER}\n  " + "\n  ".join(ONE_LINE_EACH) + "\n)\n", encoding="utf-8")

    result = SymbolCreator().create_symbol(str(lib), "B", pins=[], overwrite=True)

    assert result["success"] is True
    assert _names(lib) == ["A", "C", "B"]


@pytest.mark.unit
def test_delete_symbol_removes_every_copy_of_a_duplicated_symbol(tmp_path):
    lib = tmp_path / "t.kicad_sym"
    symbols = [_symbol("B"), _symbol("A"), _symbol("B")]
    lib.write_text(f"{HEADER}\n  " + "\n  ".join(symbols) + "\n)\n", encoding="utf-8")

    assert SymbolCreator().delete_symbol(str(lib), "B")["success"] is True
    assert _names(lib) == ["A"]


@pytest.mark.unit
def test_delete_symbol_does_not_claim_to_delete_a_unit(tmp_path):
    lib = tmp_path / "t.kicad_sym"
    text = f"{HEADER}\n  {_symbol('A')}\n)\n"
    lib.write_text(text, encoding="utf-8")

    result = SymbolCreator().delete_symbol(str(lib), "A_1_1")

    assert result["success"] is False
    assert lib.read_text(encoding="utf-8") == text


@pytest.mark.unit
@pytest.mark.parametrize("comment", COMMENTS)
def test_a_comment_line_does_not_hide_a_symbol(tmp_path, comment):
    lib = tmp_path / "t.kicad_sym"
    a, b, c = ONE_LINE_EACH
    lib.write_text(f"{HEADER}\n{comment}\n  {a}\n  {b}\n  {c}\n)\n", encoding="utf-8")

    assert SymbolCreator().delete_symbol(str(lib), "B")["success"] is True
    assert lib.read_text(encoding="utf-8") == f"{HEADER}\n{comment}\n  {a}\n  {c}\n)\n"
