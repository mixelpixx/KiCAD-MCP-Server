"""set_design_rules writes the default track width and via to the Default net
class in the .kicad_pro, so they survive a save and reload."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.design_rules import DesignRuleCommands  # noqa: E402

pytestmark = pytest.mark.unit


def _project(tmp_path: Path) -> Path:
    pro = tmp_path / "board.kicad_pro"
    pro.write_text(
        json.dumps(
            {
                "net_settings": {
                    "classes": [
                        {
                            "name": "Default",
                            "track_width": 0.25,
                            "via_diameter": 0.6,
                            "via_drill": 0.3,
                        },
                        {
                            "name": "Power",
                            "track_width": 0.5,
                            "via_diameter": 0.8,
                            "via_drill": 0.4,
                        },
                    ]
                }
            }
        )
    )
    return pro


def _board(tmp_path: Path) -> MagicMock:
    board = MagicMock(name="board")
    board.GetFileName.return_value = str(tmp_path / "board.kicad_pcb")
    return board


def _classes(pro: Path) -> dict:
    data = json.loads(pro.read_text())
    return {c["name"]: c for c in data["net_settings"]["classes"]}


def test_track_and_via_defaults_are_written_to_the_default_class(tmp_path):
    pro = _project(tmp_path)
    board = _board(tmp_path)
    result = DesignRuleCommands(board).set_design_rules(
        {"trackWidth": 0.3, "viaDiameter": 0.9, "viaDrill": 0.45}
    )

    assert result["success"] is True, result
    assert "warnings" not in result
    classes = _classes(pro)
    assert (classes["Default"]["track_width"], classes["Default"]["via_diameter"]) == (0.3, 0.9)
    assert classes["Default"]["via_drill"] == 0.45
    assert classes["Power"]["track_width"] == 0.5  # other classes untouched
    default = board.GetDesignSettings.return_value.m_NetSettings.GetDefaultNetclass.return_value
    default.SetTrackWidth.assert_called_once_with(300000)
    default.SetViaDiameter.assert_called_once_with(900000)
    default.SetViaDrill.assert_called_once_with(450000)


def test_only_the_given_default_is_changed(tmp_path):
    pro = _project(tmp_path)
    result = DesignRuleCommands(_board(tmp_path)).set_design_rules({"trackWidth": 0.2})

    assert result["success"] is True, result
    default = _classes(pro)["Default"]
    assert (default["track_width"], default["via_diameter"], default["via_drill"]) == (
        0.2,
        0.6,
        0.3,
    )


def test_clearance_alone_does_not_touch_the_project(tmp_path):
    pro = _project(tmp_path)
    before = pro.read_text()
    result = DesignRuleCommands(_board(tmp_path)).set_design_rules({"clearance": 0.18})

    assert result["success"] is True, result
    assert pro.read_text() == before


def test_missing_project_file_is_reported(tmp_path):
    result = DesignRuleCommands(_board(tmp_path)).set_design_rules({"trackWidth": 0.3})

    assert result["success"] is True, result
    assert any("kicad_pro" in w for w in result["warnings"]), result
