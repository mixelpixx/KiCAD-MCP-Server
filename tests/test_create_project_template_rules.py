"""_copy_template_project_rules: design rules and net classes from a template's .kicad_pro."""

import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.modules.setdefault("pcbnew", MagicMock())

_spec = importlib.util.spec_from_file_location(
    "project_module_rules",
    os.path.join(os.path.dirname(__file__), "..", "python", "commands", "project.py"),
)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
copy_rules = _mod._copy_template_project_rules


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_rules_and_net_classes_are_copied(tmp_path: Path) -> None:
    _write(
        tmp_path / "tpl.kicad_pro",
        {
            "board": {"design_settings": {"rules": {"min_clearance": 0.3}}},
            "net_settings": {"classes": [{"name": "Default"}, {"name": "pwr"}]},
        },
    )
    project = tmp_path / "new.kicad_pro"
    _write(project, {"board": {"viewports": []}, "net_settings": {"meta": {"version": 4}}})

    copy_rules(str(tmp_path / "tpl.kicad_pcb"), str(project))

    data = json.loads(project.read_text(encoding="utf-8"))
    assert data["board"] == {"viewports": [], "design_settings": {"rules": {"min_clearance": 0.3}}}
    assert data["net_settings"] == {
        "meta": {"version": 4},
        "classes": [{"name": "Default"}, {"name": "pwr"}],
    }


def test_drc_exclusions_of_the_template_board_are_not_copied(tmp_path: Path) -> None:
    _write(
        tmp_path / "tpl.kicad_pro",
        {
            "board": {
                "design_settings": {
                    "rules": {"min_clearance": 0.3},
                    "drc_exclusions": ["clearance|1000000|2000000|uuid-a|uuid-b"],
                }
            }
        },
    )
    project = tmp_path / "new.kicad_pro"
    _write(project, {"board": {}})

    copy_rules(str(tmp_path / "tpl.kicad_pcb"), str(project))

    data = json.loads(project.read_text(encoding="utf-8"))
    assert data["board"]["design_settings"] == {"rules": {"min_clearance": 0.3}}


def test_template_without_a_project_file_leaves_the_project_alone(tmp_path: Path) -> None:
    project = tmp_path / "new.kicad_pro"
    _write(project, {"board": {}})
    before = project.read_text(encoding="utf-8")

    copy_rules(str(tmp_path / "tpl.kicad_pcb"), str(project))

    assert project.read_text(encoding="utf-8") == before


def test_unreadable_template_project_file_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "tpl.kicad_pro").write_text("{not json", encoding="utf-8")
    project = tmp_path / "new.kicad_pro"
    _write(project, {"board": {}})

    copy_rules(str(tmp_path / "tpl.kicad_pcb"), str(project))

    assert json.loads(project.read_text(encoding="utf-8")) == {"board": {}}
