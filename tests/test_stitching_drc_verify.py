"""add_gnd_stitching_vias(verifyWithDrc=True): kicad-cli DRC on a copy, flagged vias taken back.

These run on the pcbnew stub with kicad-cli and the board writer replaced, so they check the
wiring: which violations remove a via, how the via is removed, how the child process is started,
and what happens when DRC cannot refill zones or runs out of time. The end-to-end run against
real pcbnew and kicad-cli is in test_stitching_real_pcbnew.py.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

import commands.routing as routing  # noqa: E402
import pcbnew  # noqa: E402


def _via(uuid, x_mm, y_mm):
    via = MagicMock()
    via.m_Uuid.AsString.return_value = uuid
    via.GetPosition.return_value = SimpleNamespace(x=int(x_mm * 1e6), y=int(y_mm * 1e6))
    return via


@pytest.fixture
def project(tmp_path):
    pcb = tmp_path / "board.kicad_pcb"
    pcb.write_text("(kicad_pcb)", encoding="utf-8")
    (tmp_path / "board.kicad_pro").write_text("{}", encoding="utf-8")
    (tmp_path / "board.kicad_dru").write_text("(version 1)", encoding="utf-8")
    board = MagicMock()
    board.GetFileName.return_value = str(pcb)
    return board


@pytest.fixture
def harness(monkeypatch):
    """Fake kicad-cli: writes the report given in `state['report']` and records each call."""
    state = {
        "report": {"violations": []},
        "reports": None,  # a list: one report per DRC run, in order
        "calls": [],
        "refill_supported": True,
        "deleted": [],
    }
    monkeypatch.setattr("utils.kicad_cli.resolve_kicad_cli", lambda *a, **k: "/usr/bin/kicad-cli")
    from commands.design_rules import DesignRuleCommands

    monkeypatch.setattr(
        DesignRuleCommands,
        "_cli_supports_refill",
        classmethod(lambda cls, cli: state["refill_supported"]),
    )
    monkeypatch.setattr(
        routing,
        "_write_board_copy",
        lambda board, path: Path(path).write_text("(kicad_pcb)", encoding="utf-8"),
    )
    monkeypatch.setattr(
        routing, "delete_board_item", lambda board, item: state["deleted"].append(item)
    )

    def _run(cmd, **kwargs):
        state["calls"].append((cmd, kwargs))
        copy_dir = os.path.dirname(cmd[-1])
        state["project_files"] = sorted(os.listdir(copy_dir))
        if "--refill-zones" in cmd and not state["refill_supported"]:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"unknown option")
        report = cmd[cmd.index("-o") + 1]
        data = state["reports"].pop(0) if state["reports"] is not None else state["report"]
        with open(report, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(routing.subprocess, "run", _run)
    return state


def _violation(kind, *uuids, zone=False):
    items = [{"uuid": u, "description": "Via [GND] on F.Cu - B.Cu"} for u in uuids]
    if zone:
        items.append({"uuid": "zone-1", "description": "Zone [+12V] on F.Cu"})
    return {"type": kind, "items": items}


@pytest.mark.unit
def test_flagged_vias_are_removed_with_delete_board_item(project, harness):
    a, b, c = _via("a", 1, 1), _via("b", 2, 2), _via("c", 3, 3)
    harness["report"] = {
        "violations": [
            _violation("clearance", "a"),
            _violation("silk_overlap", "b"),  # not a type a via placement causes
            _violation("hole_to_hole", "c", "unrelated-pad"),
        ]
    }
    removed, note, runs = routing._drc_reject_vias(project, [a, b, c])
    assert runs == 1
    assert removed == [
        {"x": 1.0, "y": 1.0, "rule": "clearance"},
        {"x": 3.0, "y": 3.0, "rule": "hole_to_hole"},
    ]
    assert harness["deleted"] == [a, c]
    assert note is None
    project.Remove.assert_not_called()  # a bare Remove corrupts SWIG ownership (#247)


@pytest.mark.unit
def test_drc_child_gets_its_own_stdin_and_no_console(project, harness):
    routing._drc_reject_vias(project, [_via("a", 1, 1)])
    ((cmd, kwargs),) = harness["calls"]
    assert cmd[:3] == ["/usr/bin/kicad-cli", "pcb", "drc"] and "--refill-zones" in cmd
    # one error per track by default: several vias next to one track went unreported
    assert "--all-track-errors" in cmd
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert "creationflags" in kwargs
    assert 0 < kwargs["timeout"] <= routing._DRC_VERIFY_BUDGET_S


@pytest.mark.unit
def test_project_files_go_next_to_the_copy(project, harness):
    routing._drc_reject_vias(project, [_via("a", 1, 1)])
    assert harness["project_files"] == ["board.kicad_dru", "board.kicad_pcb", "board.kicad_pro"]


@pytest.mark.unit
def test_without_refill_zone_violations_are_ignored(project, harness):
    harness["refill_supported"] = False
    a, b = _via("a", 1, 1), _via("b", 2, 2)
    harness["report"] = {
        "violations": [_violation("clearance", "a", zone=True), _violation("clearance", "b")]
    }
    removed, note, _ = routing._drc_reject_vias(project, [a, b])
    assert [r["x"] for r in removed] == [2.0]  # the stale fill is no evidence against via a
    ((cmd, _kw),) = harness["calls"]  # probed up front: no failed first run
    assert "--refill-zones" not in cmd
    assert "--all-track-errors" in cmd  # kicad-cli 8 has it
    assert note and "refill" in note


@pytest.mark.unit
def test_timeout_keeps_the_vias_and_says_so(project, harness, monkeypatch):
    def _slow(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(routing.subprocess, "run", _slow)
    removed, note, _ = routing._drc_reject_vias(project, [_via("a", 1, 1)])
    assert removed == [] and harness["deleted"] == []
    assert "longer than" in note and "run_drc" in note


@pytest.mark.unit
def test_skipped_without_kicad_cli(project, monkeypatch):
    monkeypatch.setattr("utils.kicad_cli.resolve_kicad_cli", lambda *a, **k: None)
    removed, note, runs = routing._drc_reject_vias(project, [_via("a", 1, 1)])
    assert removed == [] and "skipped" in note and runs == 0


@pytest.mark.unit
def test_board_copy_uses_the_plain_writer_not_saveboard(monkeypatch, tmp_path):
    """SaveBoard rebuilds connectivity on the live board and re-points its project."""
    calls = []
    fake_mgr = SimpleNamespace(KICAD_SEXP=1, Save=lambda kind, path, board: calls.append(path))
    monkeypatch.setattr(pcbnew, "PCB_IO_MGR", fake_mgr, raising=False)
    monkeypatch.setattr(
        pcbnew, "SaveBoard", MagicMock(side_effect=AssertionError("SaveBoard")), raising=False
    )
    routing._write_board_copy(MagicMock(), str(tmp_path / "x.kicad_pcb"))
    assert calls == [str(tmp_path / "x.kicad_pcb")]


@pytest.mark.unit
def test_tool_reports_and_drops_the_rejected_vias(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    from test_add_gnd_stitching_vias import _board, _cmd

    class _Via:
        def __init__(self, board):
            self.pos = None

        def SetPosition(self, p):
            self.pos = p

        def __getattr__(self, name):
            return lambda *a, **k: None

    monkeypatch.setattr(pcbnew, "PCB_VIA", _Via, raising=False)
    monkeypatch.setattr(pcbnew, "VECTOR2I", lambda x, y: SimpleNamespace(x=x, y=y))
    seen = {}

    def _reject(board, vias):
        seen["n"] = len(vias)
        first = vias[0].pos
        return (
            [{"x": round(first.x / 1e6, 3), "y": round(first.y / 1e6, 3), "rule": "clearance"}],
            None,
            1,
        )

    monkeypatch.setattr(routing, "_drc_reject_vias", _reject)
    out = _cmd(_board(width_mm=20, height_mm=20)).add_gnd_stitching_vias(
        {"strategies": ["grid"], "spacing": 5.0, "edgeMargin": 0.5, "verifyWithDrc": True}
    )
    assert out["success"], out
    assert seen["n"] == 16
    assert out["summary"]["drc_rejected"] == [{"x": 0.8, "y": 0.8, "rule": "clearance"}]
    assert out["summary"]["drc_runs"] == 1
    assert len(out["placed"]) == 15 and {"x": 0.8, "y": 0.8, "unit": "mm"} not in out["placed"]


LIMIT = routing._DRC_TYPE_LIMIT


@pytest.mark.unit
def test_a_type_at_the_report_limit_runs_drc_again(project, harness):
    """kicad-cli lists at most 199 violations per type: the vias past it come next run."""
    vias = [_via(f"v{k}", k, 0) for k in range(250)]
    first = [_violation("via_diameter", f"v{k}") for k in range(LIMIT)]
    second = [_violation("via_diameter", f"v{k}") for k in range(LIMIT, 250)]
    harness["reports"] = [{"violations": first}, {"violations": second}]
    removed, note, runs = routing._drc_reject_vias(project, vias)
    assert runs == 2 and len(removed) == 250 and len(harness["deleted"]) == 250
    assert note is None


@pytest.mark.unit
def test_a_limit_filled_by_old_items_is_reported_not_looped(project, harness):
    old = [_violation("clearance", f"old{k}") for k in range(LIMIT)]
    harness["reports"] = [{"violations": old}]
    removed, note, runs = routing._drc_reject_vias(project, [_via("a", 1, 1)])
    assert removed == [] and runs == 1
    assert "most it reports (199) of clearance" in note and "run_drc" in note


@pytest.mark.unit
def test_a_type_under_the_limit_runs_once(project, harness):
    harness["reports"] = [
        {"violations": [_violation("clearance", f"v{k}") for k in range(LIMIT - 1)]}
    ]
    removed, _, runs = routing._drc_reject_vias(
        project, [_via(f"v{k}", k, 0) for k in range(LIMIT + 5)]
    )
    assert runs == 1 and len(removed) == LIMIT - 1


@pytest.mark.unit
def test_a_failed_drc_run_quotes_kicad_cli(project, harness, monkeypatch):
    def _fail(cmd, **kwargs):
        return SimpleNamespace(returncode=3, stdout=b"", stderr=b"Failed to load board\n")

    monkeypatch.setattr(routing.subprocess, "run", _fail)
    removed, note, runs = routing._drc_reject_vias(project, [_via("a", 1, 1)])
    assert removed == [] and runs == 1
    assert "exit 3" in note and "Failed to load board" in note
    assert "Errno" not in note


@pytest.mark.unit
def test_vias_below_the_board_minimums_are_refused_up_front(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    from test_add_gnd_stitching_vias import _board, _cmd

    board = _board(width_mm=20, height_mm=20)
    ds = board.GetDesignSettings.return_value
    ds.m_ViasMinSize, ds.m_MinThroughDrill, ds.m_ViasMinAnnularWidth = 900_000, 500_000, 50_000
    called = []
    monkeypatch.setattr(routing, "_drc_reject_vias", lambda *a: called.append(a))
    out = _cmd(board).add_gnd_stitching_vias({"verifyWithDrc": True})  # 0.6 / 0.3 default
    assert out["success"] is False and called == []
    assert "via diameter 0.6 mm is below the board's minimum 0.9 mm" in out["errorDetails"]
    assert "through-hole drill 0.3 mm is below the board's minimum 0.5 mm" in out["errorDetails"]
    board.Add.assert_not_called()
    assert routing.via_below_board_minimums(board, 0.9, 0.5) == []
    assert routing.via_below_board_minimums(board, 0.9, 0.85) == [
        "via annular ring 0.025 mm is below the board's minimum 0.05 mm"
    ]
