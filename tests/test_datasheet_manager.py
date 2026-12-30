"""Tests for enrich_datasheets on the layouts a .kicad_sch file can have."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.datasheet_manager import DatasheetManager  # noqa: E402

# Saved by eeschema: "(symbol" and "(lib_id ...)" are on separate lines.
CANONICAL = Path(__file__).parent / "fixtures" / "canonical_schematic.kicad_sch"
C14663_URL = "https://www.lcsc.com/datasheet/C14663.pdf"


@pytest.fixture()
def saved_by_kicad(tmp_path: Path) -> Path:
    path = tmp_path / "sheet.kicad_sch"
    path.write_text(CANONICAL.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def test_fills_datasheet_in_a_file_saved_by_kicad(saved_by_kicad: Path) -> None:
    before = saved_by_kicad.read_text(encoding="utf-8")

    result = DatasheetManager().enrich_schematic(saved_by_kicad)

    assert result["updated"] == 1
    assert [(d["reference"], d["url"]) for d in result["details"]] == [("C9", C14663_URL)]
    # Only the placed symbol changes; the lib_symbols copy keeps its empty field.
    head, _, tail = before.rpartition('(property "Datasheet" ""')
    expected = f'{head}(property "Datasheet" "{C14663_URL}"{tail}'
    assert saved_by_kicad.read_text(encoding="utf-8") == expected


def test_second_run_reports_already_set(saved_by_kicad: Path) -> None:
    DatasheetManager().enrich_schematic(saved_by_kicad)
    result = DatasheetManager().enrich_schematic(saved_by_kicad)
    assert (result["updated"], result["already_set"]) == (0, 1)


@pytest.mark.parametrize(
    "head",
    [
        '(symbol (lib_id "Device:R")',
        '(symbol (lib_name "R_1") (lib_id "Device:R")',
        '(symbol\n    (lib_name "R_1")\n    (lib_id "Device:R")',
    ],
)
def test_finds_every_symbol_head(tmp_path: Path, head: str) -> None:
    path = tmp_path / "sheet.kicad_sch"
    path.write_text(
        f"(kicad_sch\n  {head}\n"
        '    (property "Reference" "R1")\n'
        '    (property "Datasheet" "~")\n'
        '    (property "LCSC" "C25804")\n'
        "  )\n)\n",
        encoding="utf-8",
    )
    assert DatasheetManager().enrich_schematic(path)["updated"] == 1
