"""Exercise the live DRC dispatcher without a running editor or CLI."""

import json
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from kicad_interface import KiCADInterface

    path = tmp_path / "my board.kicad_pcb"
    path.write_text("saved")
    path.with_suffix(".kicad_dru").write_text("custom")
    obj = KiCADInterface.__new__(KiCADInterface)
    obj.ipc_backend = MagicMock()
    obj.ipc_backend.get_open_board_path.return_value = str(path)
    obj.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    b = MagicMock()
    b.document = NS(project=NS(path=str(tmp_path)), board_filename=path.name)
    snapshot_board = MagicMock()
    monkeypatch.setattr(
        "utils.ipc_snapshot._snapshot_board", lambda source: (MagicMock(), snapshot_board)
    )
    obj.ipc_board_api._board = b
    obj.use_ipc = True
    obj.board = None
    obj._try_enable_ipc_backend = lambda force=False: False
    obj.command_routes = {
        k: lambda params: dict(success=True, source="file")
        for k in ("run_drc", "get_drc_violations")
    }

    def save(filename, include_project):
        p = Path(filename)
        assert include_project and p != path and p.name == path.name
        p.write_text("live")
        p.with_suffix(".kicad_pro").write_text("project")

    b.snapshot_board = snapshot_board
    b.snapshot_board.save_as.side_effect = save
    calls = []

    def cli(cmd, **kw):
        if "--help" not in cmd:
            calls.append(cmd)
            p = Path(cmd[-1])
            assert p.read_text() == "live"
            assert p.with_suffix(".kicad_dru").read_text() == "custom"
            assert p.with_suffix(".kicad_pro").read_text() == "project"
            if "--schematic-parity" in cmd:
                assert (p.parent / "sub/child.kicad_sch").read_text() == "child"
            out = Path(cmd[cmd.index("--output") + 1])
            out.write_text(
                "report"
                if "report" in cmd
                else json.dumps(dict(violations=[dict(severity="error"), dict(severity="warning")]))
            )
        return NS(returncode=0, stdout="--refill-zones", stderr="")

    monkeypatch.setattr(subprocess, "run", cli)
    monkeypatch.setenv("KICAD_CLI", str(Path(__file__).resolve()))
    return obj, b, path, calls


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("name", ["report.rpt", "board_drc_violations.json"])
def test_private_drc_output(tmp_path, existing, name):
    from utils.drc import _publish

    source = tmp_path / "source"
    source.write_bytes(b"new report")
    destination = tmp_path / name
    if existing:
        destination.write_bytes(b"old report")
        destination.chmod(0o600)
    previous = os.umask(0o002)
    try:
        _publish(source, destination)
    finally:
        os.umask(previous)
    assert destination.read_bytes() == b"new report"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_live_report(setup):
    obj, b, p, calls = setup
    report = p.parent / "new/report.rpt"
    r = obj.handle_command("run_drc", dict(reportPath=str(report)))
    assert r["success"] and r["_realtime"] and r["checkedSource"] == "ipc_snapshot", r
    assert r["summary"]["total"] == 2 and report.read_text() == "report"
    assert len(calls) == 2 and calls[0][-1] == calls[1][-1] and not Path(calls[0][-1]).exists()
    assert "--refill-zones" in calls[0]
    out = Path(r["violationsFile"])
    assert out.parent == p.parent
    data = json.loads(out.read_text())
    assert data["board"] == str(p) and data["checkedSource"] == "ipc_snapshot"
    assert p.read_text() == "saved"
    b.save.assert_not_called()


@pytest.mark.parametrize("severity", ["error", "warning", "all"])
def test_fresh_violations(setup, severity):
    obj, b, p, calls = setup
    for n in range(2):
        r = obj.handle_command("get_drc_violations", dict(severity=severity))
        assert r["success"] and r["_realtime"] and r["checkedSource"] == "ipc_snapshot", r
        assert [v["severity"] for v in r["violations"]] == (
            ["error", "warning"] if severity == "all" else [severity]
        )
        assert Path(r["violationsFile"]).exists() and len(calls) == n + 1


def test_parity_uses_saved_hierarchy(setup):
    obj, b, p, calls = setup
    p.with_suffix(".kicad_sch").write_text(
        '(kicad_sch (sheet (property "Sheetfile" "sub/child.kicad_sch")))'
    )
    (p.parent / "sub").mkdir()
    (p.parent / "sub/child.kicad_sch").write_text("child")
    r = obj.handle_command("run_drc", dict(schematicParity=True))
    assert r["success"] and not r["warnings"], r
    assert "saved schematic" in " ".join(r["notes"])


@pytest.mark.parametrize("name", ["../outside.kicad_sch", "missing.kicad_sch"])
def test_unavailable_child(setup, name):
    obj, b, p, calls = setup
    p.with_suffix(".kicad_sch").write_text(f'(kicad_sch (sheet (property "Sheetfile" "{name}")))')
    r = obj.handle_command("run_drc", dict(schematicParity=True))
    assert not r["success"] and not calls


@pytest.mark.parametrize("command", ["run_drc", "get_drc_violations"])
@pytest.mark.parametrize("mode", ["closed", "changed", "snapshot", "missing_project", "pinned"])
def test_routing(setup, command, mode):
    from kicad_api.base import ConnectionError as IPCConnectionError

    obj, b, p, calls = setup
    if mode == "closed":
        obj.ipc_backend.get_open_board_path.return_value = None
    elif mode == "changed":
        b.document.board_filename = "other.kicad_pcb"
    elif mode == "snapshot":
        b.snapshot_board.save_as.side_effect = IPCConnectionError("lost")
    elif mode == "missing_project":
        b.snapshot_board.save_as.side_effect = None
    else:
        obj.session_backend = "ipc"
        obj.session_board_path = str(p.parent / "other.kicad_pcb")
    r = obj.handle_command(command, {})
    if mode in ("closed", "pinned"):
        assert r.get("source") == "file" and not r["_realtime"], r
    else:
        assert not r["success"] and not r.get("_no_open_document"), r
    if mode not in ("snapshot", "missing_project"):
        b.snapshot_board.save_as.assert_not_called()
    assert not calls


@pytest.mark.parametrize("suffix", [".kicad_pcb", ".kicad_pro", "_drc_violations.json"])
def test_protect_inputs_and_json(setup, suffix):
    obj, b, p, calls = setup
    r = obj.handle_command("run_drc", dict(reportPath=str(p.parent / (p.stem + suffix))))
    assert not r["success"] and p.read_text() == "saved"


def test_library_paths(setup):
    obj, b, p, calls = setup
    (p.parent / "fp-lib-table").write_text('(fp_lib_table (lib (uri "${KIPRJMOD}/local.pretty")))')

    def cli(cmd, **kw):
        table = Path(cmd[-1]).parent / "fp-lib-table"
        assert (p.parent / "local.pretty").as_posix() in table.read_text()
        Path(cmd[cmd.index("--output") + 1]).write_text("{}")
        return NS(returncode=0, stdout="", stderr="")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "run", cli)
        r = obj.handle_command("run_drc", dict(refillZones=False))
    assert r["success"], r


@pytest.mark.parametrize("command", ["run_drc", "get_drc_violations"])
@pytest.mark.parametrize("mode", ["changed", "closed", "disconnected"])
@pytest.mark.parametrize("target", ["implicit", "conflict", "same_board"])
def test_pinned_drc_fallback(setup, monkeypatch, command, mode, target):
    from commands.design_rules import DesignRuleCommands

    obj, live, path, calls = setup
    other = path.with_name("other.kicad_pcb")
    other.write_text("other")
    obj.session_backend = "ipc"
    obj.session_board_path = str(path)
    obj.board = MagicMock()
    obj.board.GetFileName.return_value = str(path if target == "same_board" else other)
    obj.command_routes[command] = getattr(DesignRuleCommands(obj.board), command)
    live.document.board_filename = other.name
    obj.ipc_backend.get_open_board_path.return_value = str(other) if mode == "changed" else None
    if mode == "disconnected":
        # Simulate a closed editor without sending the process probe to the DRC stub.
        monkeypatch.setattr("kicad_interface.KiCADProcessManager.is_running", lambda: False)
        obj.ipc_backend.is_connected.return_value = False
        obj._safe_load_board = lambda _: obj.board
        obj._update_command_handlers = lambda: None
        obj._record_board_signature = lambda: None

    def cli(cmd, **kwargs):
        calls.append(cmd)
        if "--help" not in cmd:
            Path(cmd[cmd.index("--output") + 1]).write_text('{"violations": []}')
        return NS(returncode=0, stdout="--refill-zones", stderr="")

    monkeypatch.setattr(subprocess, "run", cli)
    params = {"pcbPath": str(other)} if target == "conflict" else {}
    report = path.with_suffix(".rpt")
    if command == "run_drc":
        params["reportPath"] = str(report)
    result = obj.handle_command(command, params)
    live.snapshot_board.save_as.assert_not_called()
    assert other.read_text() == "other" and path.read_text() == "saved"
    assert not (path.parent / "other_drc_violations.json").exists()
    if target == "same_board":
        assert result["success"] and not result["_realtime"], result
        assert calls and calls[-1][-1] == str(path)
        assert (path.parent / f"{path.stem}_drc_violations.json").exists()
    else:
        assert not result["success"] and "match" in result["message"].lower(), result
        assert not calls and not report.exists()
        assert not list(path.parent.glob("*_drc_violations.json"))


def test_file_report_cannot_replace_board(setup):
    from commands.design_rules import DesignRuleCommands

    _, _, p, _ = setup
    cmd = DesignRuleCommands(NS(GetFileName=lambda: str(p)))
    r = cmd.run_drc(dict(reportPath=str(p)))
    assert not r["success"] and "conflict" in r["errorDetails"]


@pytest.mark.parametrize("command", ["run_drc", "get_drc_violations"])
@pytest.mark.parametrize("mode", ["live", "closed", "offline"])
@pytest.mark.parametrize("key", ["boardPath", "pcbPath", "both"])
def test_reject_mismatched_target(setup, monkeypatch, command, mode, key):
    from commands.design_rules import DesignRuleCommands

    obj, board, path, _ = setup
    other = path.with_name("other.kicad_pcb")
    other.write_text("other")
    obj.board = MagicMock()
    obj.board.GetFileName.return_value = str(path)
    handler = MagicMock(wraps=getattr(DesignRuleCommands(obj.board), command))
    obj.command_routes[command] = handler
    if mode == "closed":
        obj.ipc_backend.get_open_board_path.return_value = None
    elif mode == "offline":
        obj.use_ipc = False
    cli = MagicMock(wraps=subprocess.run)
    monkeypatch.setattr(subprocess, "run", cli)
    params = dict(boardPath=str(path), pcbPath=str(other)) if key == "both" else {key: str(other)}
    report = path.with_suffix(".rpt")
    if command == "run_drc":
        params["reportPath"] = str(report)
    result = obj.handle_command(command, params)
    if mode == "live":
        handler.assert_not_called()
    else:
        handler.assert_called_once_with(params)
    cli.assert_not_called()
    board.snapshot_board.save_as.assert_not_called()
    assert not result["success"] and "match" in result["message"].lower(), result
    assert not report.exists() and not list(path.parent.glob("*_drc_violations.json"))
