"""create_project writes the .kicad_pro before the board loads its project (#655).

pcbnew keeps one in-memory project per path for the whole process, and
``LoadBoard`` reuses it without re-reading the file. create_project used to save
the board first, so that project was built from KiCad's defaults, and writing
the template's rules into the file afterwards never reached it: after
``open_project`` the rules read as defaults for the rest of the session.

The board is now created with ``pcbnew.NewBoard``, which loads the file written
just before. NewBoard saves the project back in KiCad's own format, so the
server's file is written again afterwards, and the board is saved without
touching the project file (``aSkipSettings``).
"""

import importlib.util
import os
import sys
from unittest.mock import MagicMock, mock_open, patch

sys.modules.setdefault("pcbnew", MagicMock())

_spec = importlib.util.spec_from_file_location(
    "project_module_cache",
    os.path.join(os.path.dirname(__file__), "..", "python", "commands", "project.py"),
)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
ProjectCommands = _mod.ProjectCommands


def _create(template_exists: bool, has_new_board: bool = True):
    calls = []
    pcbnew = MagicMock()
    if has_new_board:
        pcbnew.NewBoard.side_effect = lambda path: calls.append(("NewBoard", path)) or MagicMock()
    else:
        del pcbnew.NewBoard  # pcbnew without the NewBoard helper
    pcbnew.LoadBoard.side_effect = lambda path: calls.append(("LoadBoard", path)) or MagicMock()
    pcbnew.SaveBoard.side_effect = lambda *args: calls.append(("SaveBoard", args[0], args[2:]))

    def exists(path):
        return template_exists and str(path).endswith("tpl.kicad_pcb")

    with (
        patch.object(_mod, "pcbnew", pcbnew),
        patch.object(
            _mod, "write_kicad_pro", side_effect=lambda path, **k: calls.append(("write", path))
        ),
        patch.object(
            _mod,
            "_copy_template_project_rules",
            side_effect=lambda tpl, path: calls.append(("rules", path)),
        ),
        patch("os.makedirs"),
        patch("os.path.exists", side_effect=exists),
        patch("builtins.open", mock_open()),
    ):
        params = {"name": "p", "path": "/work"}
        if template_exists:
            params["template"] = "/templates/tpl.kicad_pcb"
        result = ProjectCommands().create_project(params)
    assert result["success"] is True, result
    return [c[0] for c in calls], calls


def test_project_file_with_template_rules_is_written_before_the_board_exists():
    names, _ = _create(template_exists=True)

    assert names == [
        "LoadBoard",  # the template
        "write",
        "rules",
        "NewBoard",  # loads the file just written
        "write",  # NewBoard rewrote it in KiCad's format; put the server's back
        "rules",
        "SaveBoard",
    ]


def test_without_a_template_no_rules_are_copied():
    names, _ = _create(template_exists=False)

    assert names == ["write", "NewBoard", "write", "SaveBoard"]


def test_the_board_is_saved_without_rewriting_the_project_file():
    _, calls = _create(template_exists=True)

    save = [c for c in calls if c[0] == "SaveBoard"]
    assert len(save) == 1
    assert save[0][1].replace("\\", "/").endswith("/work/p.kicad_pcb")
    assert save[0][2] == (True,)  # aSkipSettings


def test_new_board_gets_the_board_path():
    _, calls = _create(template_exists=False)

    new_board = [c for c in calls if c[0] == "NewBoard"]
    assert new_board[0][1].replace("\\", "/").endswith("/work/p.kicad_pcb")


def test_without_new_board_falls_back_to_a_plain_board():
    names, _ = _create(template_exists=False, has_new_board=False)

    assert names == ["write", "SaveBoard"]
