"""3D exports must use the live PCB without moving or saving the editor document."""

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from commands.export import ExportCommands

pytestmark = pytest.mark.unit


def _live(tmp_path):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock()
    board = iface.ipc_board_api._get_board.return_value
    board.document.board_filename = "test.kicad_pcb"
    board.document.project.path = str(tmp_path)
    board.document.project.name = "other.project"
    assert "export_3d" in iface.FILE_ANSWERABLE_READS
    assert "export_3d" not in iface._BOARD_READS_WITHOUT_IPC
    return board, getattr(iface, iface.IPC_CAPABLE_COMMANDS["export_3d"])


@pytest.fixture
def cli(monkeypatch):
    # Windows platform detection during import may itself run a subprocess.
    import kicad_interface  # noqa: F401

    monkeypatch.setattr(ExportCommands, "_find_kicad_cli", lambda self: "kicad-cli")
    monkeypatch.setattr(
        "utils.ipc_snapshot._snapshot_board", lambda board: (MagicMock(), board.copy)
    )
    run = MagicMock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, "run", run)
    return run


@pytest.mark.parametrize("fmt", ["STEP", "VRML", "STL"])
def test_snapshot_and_project_relative_models(tmp_path, cli, fmt):
    board, export = _live(tmp_path)
    source = tmp_path / "test.kicad_pcb"
    source.write_text("saved")
    for relative in (
        "my parts/a.step",
        "b.wrl",
        "models/c.step",
        "my parts/old.step",
        "local.step",
    ):
        model = tmp_path / relative
        model.parent.mkdir(exist_ok=True)
        model.touch()
    snapshot = r"""(kicad_pcb
        (footprint "R"
            (model "${KIPRJMOD}/my parts/a.step")
            (model "b.wrl")
            (model "$(KIPRJMOD)/my parts/old.step")
            (model "Resistor_SMD.3dshapes/R.step")
            (model "./local.step")
            (model "${KIPRJMOD}\\models\\c.step")
            (model "${KICAD11_3DMODEL_DIR}/lib.step")
            (model "kicad-embed://embedded.step")
        ))"""
    board.copy.save_as.side_effect = lambda name, include_project: Path(name).write_text(snapshot)

    def check(cmd, **kwargs):
        assert cmd[3] == fmt.lower()
        assert kwargs["stdin"] == subprocess.DEVNULL
        copy = Path(cmd[-1])
        assert copy != source
        text = copy.read_text()
        assert (tmp_path / "my parts/a.step").as_posix() in text
        assert (tmp_path / "b.wrl").as_posix() in text
        assert (tmp_path / "my parts/old.step").as_posix() in text
        assert '"Resistor_SMD.3dshapes/R.step"' in text
        assert (tmp_path / "local.step").as_posix() in text
        assert (tmp_path / "models/c.step").as_posix() in text
        assert '"${KICAD11_3DMODEL_DIR}/lib.step"' in text
        assert '"kicad-embed://embedded.step"' in text
        return subprocess.CompletedProcess(cmd, 0)

    cli.side_effect = check
    result = export({"format": fmt, "outputPath": str(tmp_path / "out")})
    assert result["success"], result
    board.save_as.assert_not_called()
    assert not Path(board.copy.save_as.call_args.args[0]).parent.exists()
    assert source.read_text() == "saved"
    board.save.assert_not_called()


def test_failed_snapshot_never_uses_saved_board(tmp_path, cli):
    board, export = _live(tmp_path)
    board.copy.save_as.return_value = False
    result = export({"outputPath": str(tmp_path / "out.step")})
    assert not result["success"] and not result.get("_no_open_document")
    cli.assert_not_called()


def test_silent_cli_failure_reports_exit_code(tmp_path, cli):
    board, export = _live(tmp_path)
    board.copy.save_as.side_effect = lambda name, include_project: Path(name).write_text("board")
    cli.return_value = subprocess.CompletedProcess([], 17, "", "")
    result = export({"outputPath": str(tmp_path / "out.step")})
    assert not result["success"]
    assert "17" in result["errorDetails"]


def test_cannot_overwrite_source(tmp_path, cli):
    board, export = _live(tmp_path)
    result = export({"outputPath": str(tmp_path / "test.kicad_pcb")})
    assert not result["success"]
    board.copy.save_as.assert_not_called()
    board.save_as.assert_not_called()
    cli.assert_not_called()


def test_file_mode_uses_saved_path(tmp_path, cli):
    board = MagicMock()
    source = tmp_path / "test.kicad_pcb"
    source.touch()
    board.GetFileName.return_value = str(source)
    result = ExportCommands(board).export_3d(
        {"outputPath": str(tmp_path / "out.step"), "includeComponents": False}
    )
    assert result["success"]
    cmd = cli.call_args.args[0]
    assert cmd[-1] == str(source) and "--no-components" in cmd


@pytest.mark.parametrize("live", [True, False])
def test_output_alias_of_design_file_is_rejected(tmp_path, cli, live):
    board, export = _live(tmp_path)
    original = tmp_path / ("other.project.kicad_pro" if live else "test.kicad_pcb")
    original.write_text("saved")
    alias = tmp_path / "model.step"
    os.link(original, alias)
    if not live:
        board.GetFileName.return_value = str(original)
        export = ExportCommands(board).export_3d
    assert not export({"outputPath": str(alias)})["success"]
    cli.assert_not_called()


@pytest.mark.parametrize("status", ["empty", "open", "timeout", "ping_timeout"])
def test_dispatch_requires_confirmed_absence_for_file_fallback(tmp_path, status):
    pytest.importorskip("kipy.proto.common.types")
    _, export = _live(tmp_path)
    iface = export.__self__
    iface.use_ipc = True
    iface.board = None
    iface._try_enable_ipc_backend = MagicMock()
    iface._live_board_access = MagicMock(return_value=None)
    iface._refuse_if_schematic_open = MagicMock(return_value=None)
    iface._load_board_named_by_params = MagicMock(return_value=None)
    if status == "ping_timeout":
        iface.session_backend = "ipc"
        iface.ipc_backend = MagicMock()
        iface.ipc_backend.is_connected.return_value = False
        iface._kicad_closed_pinned_board = MagicMock(return_value=False)
        iface._downgrade_session_to_swig = MagicMock()
    iface.ipc_board_api._get_board.return_value = None
    probe = iface.ipc_board_api._kicad.get_open_documents
    if status == "timeout":
        iface.ipc_board_api._get_board.side_effect = ConnectionError()
        probe.side_effect = TimeoutError()
    else:
        probe.return_value = [] if status == "empty" else [object()]
    saved = MagicMock(return_value={"success": True})
    iface.command_routes = {"export_3d": saved}
    result = iface.handle_command("export_3d", {})
    assert saved.called == (status == "empty")
    assert result["success"] == (status == "empty"), result
    if status == "ping_timeout":
        iface._downgrade_session_to_swig.assert_not_called()
        assert "not answering over IPC" in result["message"]
        assert result["_backend"] == "ipc" and not result["_realtime"]
        return
    assert result["_backend"] == ("swig" if status == "empty" else "ipc")
