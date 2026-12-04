"""export_bom writes a grouped row's references as text in CSV, XML and HTML."""

import csv
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.export import ExportCommands  # noqa: E402

pytestmark = pytest.mark.unit


def _footprint(ref: str, value: str) -> MagicMock:
    fp = MagicMock(name=f"footprint_{ref}")
    fp.GetReference.return_value = ref
    fp.GetValue.return_value = value
    fp.GetFPID.return_value.GetUniStringLibId.return_value = "Resistor_SMD:R_0402_1005Metric"
    fp.GetLayer.return_value = 0
    fp.IsExcludedFromBOM.return_value = False
    return fp


def _export(tmp_path: Path, fmt: str, suffix: str) -> Path:
    board = MagicMock(name="board")
    board.GetFootprints.return_value = [
        _footprint("R1", "1k"),
        _footprint("R2", "1k"),
        _footprint("R3", "<1R"),
    ]
    board.GetLayerName.return_value = "F.Cu"
    out = tmp_path / f"bom.{suffix}"
    result = ExportCommands(board).export_bom({"outputPath": str(out), "format": fmt})
    assert result["success"] is True, result
    return out


def test_csv_references_are_comma_separated(tmp_path):
    with open(_export(tmp_path, "CSV", "csv"), newline="") as f:
        rows = {row["value"]: row for row in csv.DictReader(f)}
    assert rows["1k"]["references"] == "R1, R2"
    assert rows["1k"]["quantity"] == "2"
    assert rows["<1R"]["references"] == "R3"


def test_xml_references_are_comma_separated(tmp_path):
    root = ET.parse(_export(tmp_path, "XML", "xml")).getroot()
    refs = {c.findtext("value"): c.findtext("references") for c in root}
    assert refs == {"1k": "R1, R2", "<1R": "R3"}


def test_html_cells_are_text_and_escaped(tmp_path):
    page = _export(tmp_path, "HTML", "html").read_text()
    assert "<td>R1, R2</td>" in page
    assert "<td>&lt;1R</td>" in page
    assert "['R1'" not in page


@pytest.mark.parametrize("group_by_value", [True, False])
def test_empty_or_all_excluded_csv_writes_headers_without_crashing(tmp_path, group_by_value):
    excluded = _footprint("H1", "MountingHole")
    excluded.IsExcludedFromBOM.return_value = True
    board = MagicMock(name="board")
    board.GetFootprints.return_value = [excluded]
    board.GetLayerName.return_value = "F.Cu"

    out = tmp_path / "empty_bom.csv"
    result = ExportCommands(board).export_bom(
        {"outputPath": str(out), "format": "CSV", "groupByValue": group_by_value}
    )

    assert result["success"] is True, result
    assert result["file"]["componentCount"] == 0
    assert result["excludedFromBom"] == ["H1"]
    with open(out, newline="") as f:
        reader = csv.DictReader(f)
        assert list(reader) == []
        expected_headers = (
            ["value", "footprint", "quantity", "references"]
            if group_by_value
            else ["reference", "value", "footprint", "layer"]
        )
        assert reader.fieldnames == expected_headers


@pytest.mark.parametrize("group_by_value", [True, False])
def test_empty_bom_html_writes_table_headers_without_crashing(tmp_path, group_by_value):
    board = MagicMock(name="board")
    board.GetFootprints.return_value = []
    board.GetLayerName.return_value = "F.Cu"

    out = tmp_path / "empty_bom.html"
    result = ExportCommands(board).export_bom(
        {"outputPath": str(out), "format": "HTML", "groupByValue": group_by_value}
    )

    assert result["success"] is True, result
    assert result["file"]["componentCount"] == 0
    page = out.read_text()
    if group_by_value:
        assert "<th>value</th>" in page
        assert "<th>references</th>" in page
    else:
        assert "<th>reference</th>" in page
        assert "<th>layer</th>" in page
    assert "<td>" not in page
