"""Reloading an open schematic on Linux (File > Revert over AT-SPI)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

import kicad_interface  # noqa: E402
from kicad_interface import KiCADInterface, KiCADProcessManager  # noqa: E402

from utils import interactive_schematic, schematic_focus  # noqa: E402
from utils import schematic_reload_atspi as atspi  # noqa: E402

RU_PROMPT = "Вернуть '%s' (и все вложенные листы) к последней сохранённой версии?"


def test_title_parts():
    assert atspi.split_title("*proj — Редактор схем") == (True, "proj", "Редактор схем")
    assert atspi.split_title("proj — Schematic Editor") == (False, "proj", "Schematic Editor")


def test_title_shows_only_this_project():
    assert atspi.title_shows("proj", ["proj"])
    assert atspi.title_shows("proj [/power/]", ["proj"])
    assert not atspi.title_shows("proj2", ["proj"])


@pytest.mark.parametrize("prompt", [atspi.MSG_PROMPT, RU_PROMPT])
def test_prompt_must_name_exactly_this_file(tmp_path, prompt):
    root = tmp_path / "proj.kicad_sch"
    prompts = {atspi.MSG_PROMPT, RU_PROMPT}
    assert atspi.prompt_matches(prompt % root, prompts, root)
    assert not atspi.prompt_matches(prompt % (tmp_path / "other.kicad_sch"), prompts, root)
    assert not atspi.prompt_matches("Save changes to 'proj' before closing?", prompts, root)


def test_probe_needs_a_lock_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        interactive_schematic, "_linux_schematic_editor", lambda *a: {"state": "clean"}
    )
    root = tmp_path / "proj.kicad_sch"
    assert interactive_schematic.probe_open_schematic(root)["state"] == "absent"
    (tmp_path / "~proj.kicad_sch.lck").write_text("{}")
    assert interactive_schematic.probe_open_schematic(root)["state"] == "clean"


@pytest.fixture
def run(tmp_path, monkeypatch):
    sch = tmp_path / "proj.kicad_sch"
    sch.write_text("(kicad_sch)")
    (tmp_path / "proj.kicad_pro").write_text("{}")
    monkeypatch.setattr(kicad_interface, "ALLOW_OPEN_SCHEMATIC_EDITS", False)
    monkeypatch.setattr(interactive_schematic, "LINUX_RELOAD", True)
    monkeypatch.setattr(KiCADProcessManager, "is_running", staticmethod(lambda: False))

    def _run(probe, reload="reloaded", writes=True):
        log = []
        iface = KiCADInterface.__new__(KiCADInterface)
        iface.use_ipc = False
        iface.ipc_backend = None
        iface.ipc_board_api = None
        iface.board = None
        iface.session_backend = None
        iface.session_board_path = None
        iface._last_auto_save_status = None

        def handler(params):
            log.append("edit")
            if writes:
                sch.write_text("(kicad_sch (edited))")
            return {"success": True}

        def reload_(root):
            log.append("reload")
            return {"state": reload}

        iface.command_routes = {"add_schematic_wire": handler}
        monkeypatch.setattr(
            interactive_schematic, "probe_open_schematic", lambda root: {"state": probe}
        )
        monkeypatch.setattr(interactive_schematic, "reload_open_schematic", reload_)
        monkeypatch.setattr(schematic_focus, "show_part", lambda ref, *a: log.append(ref) or True)
        result = iface.handle_command("add_schematic_wire", {"schematicPath": str(sch)})
        return result, log

    return _run


def test_open_schematic_is_edited_then_reloaded(run):
    result, log = run("clean")
    assert result["success"] is True
    assert result["schematicReloaded"] is True
    assert log == ["edit", "reload"]


@pytest.mark.parametrize("state", ["dirty", "failed"])
def test_unsaved_or_busy_editor_refuses_the_edit(run, state):
    result, log = run(state)
    assert result["success"] is False
    assert result["schematicOpenInKicad"] is True
    assert log == []


def test_no_reload_when_nothing_was_written(run):
    result, log = run("clean", writes=False)
    assert result["success"] is True
    assert log == ["edit"]


def test_failed_reload_is_reported(run):
    result, _ = run("clean", reload="dirty")
    assert result["success"] is True
    assert result["schematicReloaded"] is False
    assert "Do not save there" in result["warnings"][0]


def test_closed_schematic_is_edited_without_reload(run):
    result, log = run("absent")
    assert result["success"] is True
    assert log == ["edit"]
