"""export_bom leaves out footprints marked "Exclude from bill of materials"."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.export import ExportCommands  # noqa: E402

pytestmark = pytest.mark.unit


def _footprint(ref: str, value: str, fpid: str, excluded: bool = False) -> MagicMock:
    fp = MagicMock(name=f"footprint_{ref}")
    fp.GetReference.return_value = ref
    fp.GetValue.return_value = value
    fp.GetFPID.return_value.GetUniStringLibId.return_value = fpid
    fp.GetLayer.return_value = 0
    fp.IsExcludedFromBOM.return_value = excluded
    return fp


def _board(footprints) -> MagicMock:
    board = MagicMock(name="board")
    board.GetFootprints.return_value = footprints
    board.GetLayerName.return_value = "F.Cu"
    return board


def _parts():
    return [
        _footprint("R1", "1k", "Resistor_SMD:R_0402_1005Metric"),
        _footprint("R2", "1k", "Resistor_SMD:R_0402_1005Metric"),
        _footprint("H1", "MountingHole", "MountingHole:MountingHole_3.2mm_M3", excluded=True),
        _footprint("H2", "MountingHole", "MountingHole:MountingHole_3.2mm_M3", excluded=True),
    ]


@pytest.mark.parametrize("group", [True, False])
def test_footprints_excluded_from_bom_are_left_out(tmp_path, group):
    out = tmp_path / "bom.json"
    result = ExportCommands(_board(_parts())).export_bom(
        {"outputPath": str(out), "format": "JSON", "groupByValue": group}
    )

    assert result["success"] is True, result
    assert result["excludedFromBom"] == ["H1", "H2"]
    components = json.loads(out.read_text())["components"]
    if group:
        assert [(c["value"], c["references"]) for c in components] == [("1k", ["R1", "R2"])]
    else:
        assert sorted(c["reference"] for c in components) == ["R1", "R2"]
    assert result["file"]["componentCount"] == len(components)


def test_nothing_excluded_reports_an_empty_list(tmp_path):
    out = tmp_path / "bom.json"
    parts = [_footprint("R1", "1k", "Resistor_SMD:R_0402_1005Metric")]
    result = ExportCommands(_board(parts)).export_bom({"outputPath": str(out), "format": "JSON"})

    assert result["success"] is True, result
    assert result["excludedFromBom"] == []
    assert json.loads(out.read_text())["components"][0]["references"] == ["R1"]
