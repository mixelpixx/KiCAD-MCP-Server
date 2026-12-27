"""Exercise the Specctra IPC route with a separate snapshot client."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from commands.freerouting import FreeroutingCommands

pytestmark = pytest.mark.unit
DSN = """(pcb temp.dsn
  (structure
    (layer "Top copper" (type signal))
  )
  (network
    (class kicad_default SIG)
    (class "Power rail" VCC (rule (width 2000)))
  )
)"""


@pytest.fixture
def live(tmp_path, monkeypatch):
    from kicad_interface import KiCADInterface

    pcb = tmp_path / "my board.kicad_pcb"
    pcb.write_bytes(b"saved")
    obj = KiCADInterface.__new__(KiCADInterface)
    obj.board = None
    obj.session_backend = "ipc"
    obj.session_board_path = str(pcb)
    obj.use_ipc = True
    obj._try_enable_ipc_backend = MagicMock()
    obj.ipc_backend = MagicMock()
    obj.ipc_backend.running_kicad_version.return_value = (11, 0, 0)
    obj.ipc_board_api = MagicMock()
    obj.ipc_board_api.get_open_board_path.return_value = str(pcb)
    obj.ipc_backend.get_open_board_path.return_value = str(pcb)
    board = obj.ipc_board_api._get_board.return_value
    board.document = NS(project=NS(path=str(tmp_path)), board_filename=pcb.name)
    board.get_zones.return_value = []
    saved = MagicMock(return_value={"success": True, "source": "saved"})
    obj.command_routes = {"export_dsn": saved}
    snapshot = MagicMock()
    monkeypatch.setattr("utils.ipc_snapshot._snapshot_board", lambda b: (MagicMock(), snapshot))
    project = {"net_settings": {"classes": [{"name": "Default"}, {"name": "Power rail"}]}}

    def save(filename, include_project):
        path = Path(filename)
        assert include_project and path.name == pcb.name and path != pcb
        path.write_bytes(b"unsaved")
        path.with_suffix(".kicad_pro").write_bytes(json.dumps(project).encode())

    snapshot.save_as.side_effect = save
    monkeypatch.setenv("KICAD_CLI", sys.executable)

    def cli(cmd, **kwargs):
        assert cmd[1:4] == ["pcb", "export", "specctra"]
        assert Path(cmd[-1]).read_bytes() == b"unsaved"
        out = Path(cmd[cmd.index("-o") + 1])
        assert out.parent != pcb.parent
        out.write_bytes(DSN.encode())
        return NS(returncode=0)

    runner = MagicMock(side_effect=cli)
    monkeypatch.setattr(subprocess, "run", runner)
    return obj, pcb, board, snapshot, saved, runner


def test_live_default(live):
    obj, pcb, board, snapshot, saved, runner = live
    result = obj.handle_command("export_dsn", {"boardPath": str(pcb)})
    assert result["success"] and result["_realtime"], result
    out = pcb.with_suffix(".dsn")
    assert result["path"] == str(out) and result["size_bytes"] == out.stat().st_size
    assert result["netClasses"]["applied"] == ["Power rail"]
    assert result["keepoutOutlinesAdded"] == 0
    assert pcb.read_bytes() == b"saved"
    assert not Path(snapshot.save_as.call_args.args[0]).exists()
    saved.assert_not_called()
    board.save.assert_not_called()


@pytest.mark.parametrize(
    "mode",
    [
        "mismatch",
        "pin",
        "cached",
        "snapshot",
        "project",
        "timeout",
        "missing",
        "invalid",
        "cli",
        "alias",
    ],
)
def test_no_stale_success_or_disk_retry(live, mode):
    obj, pcb, board, snapshot, saved, runner = live
    out = pcb.with_suffix(".dsn")
    out.write_bytes(b"old")
    params = {"outputPath": str(out)}
    if mode == "mismatch":
        params["boardPath"] = str(pcb.with_name("other.kicad_pcb"))
    elif mode == "pin":
        obj.session_board_path = str(pcb.with_name("other.kicad_pcb"))
    elif mode == "cached":
        board.document.board_filename = "other.kicad_pcb"
    elif mode == "snapshot":
        snapshot.save_as.side_effect = TimeoutError("busy")
    elif mode == "project":
        snapshot.save_as.side_effect = lambda name, include_project: Path(name).write_bytes(b"pcb")
    elif mode == "timeout":
        runner.side_effect = subprocess.TimeoutExpired("cli", 360)
    elif mode == "missing":
        runner.side_effect = lambda *a, **k: NS(returncode=0)
    elif mode == "invalid":

        def invalid(cmd, **kwargs):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"not a DSN")
            return NS(returncode=0)

        runner.side_effect = invalid
    elif mode == "cli":
        runner.side_effect = lambda *a, **k: NS(returncode=1, stderr="error", stdout="")
    else:
        params["outputPath"] = str(pcb)
    result = obj.handle_command("export_dsn", params)
    assert not result["success"], result
    assert out.read_bytes() == b"old" and pcb.read_bytes() == b"saved"
    saved.assert_not_called()
    if mode in ("mismatch", "pin", "cached", "alias"):
        snapshot.save_as.assert_not_called()


@pytest.mark.parametrize("change", ["stable", "snapshot", "cli"])
def test_extra_keepout(live, change):
    obj, pcb, board, snapshot, saved, runner = live

    def polygon(x):
        nodes = [
            NS(point=NS(x_nm=a, y_nm=b), HasField=lambda field: True)
            for a, b in [(x, 0), (x, 1000000), (x + 1000000, 0)]
        ]
        return NS(outline=NS(nodes=nodes))

    board.get_layer_name.return_value = "Top copper"
    board.get_zones.return_value = [
        NS(
            is_rule_area=lambda: True,
            layers=["F.Cu"],
            proto=NS(
                rule_area_settings=NS(keepout_tracks=True, keepout_vias=False),
                outline=NS(polygons=[polygon(0), polygon(5000000)]),
            ),
        )
    ]
    out = pcb.parent / "out" / "manual routing.dsn"
    nodes = board.get_zones.return_value[0].proto.outline.polygons[1].outline.nodes
    nodes[0].point.x_nm = 123456100
    nodes[1].point.x_nm = 123456490
    out.parent.mkdir()
    out.write_bytes(b"old")
    if change != "stable":
        operation = runner if change == "cli" else snapshot.save_as
        original = operation.side_effect

        def move(*args, **kwargs):
            result = original(*args, **kwargs)
            nodes[0].point.x_nm += 1
            return result

        operation.side_effect = move
    result = obj.handle_command("export_dsn", {"outputPath": str(out)})
    if change == "snapshot":
        assert not result["success"] and out.read_bytes() == b"old"
        return
    assert result["success"] and result["keepoutOutlinesAdded"] == 1, result
    assert '"Top copper" 0 123456.1 0 123456.49 -1000 6000 0' in out.read_text()


def test_composite_class_is_not_reported_missing(live):
    obj, pcb, _, _, _, runner = live

    def cli(cmd, **kwargs):
        Path(cmd[cmd.index("-o") + 1]).write_bytes(
            DSN.replace("Power rail", "Power rail,Default").encode()
        )
        return NS(returncode=0)

    runner.side_effect = cli
    result = obj.handle_command("export_dsn", {})
    assert result["netClasses"]["applied"] == ["Power rail"]
    assert "warning" not in result["netClasses"]


def test_closed_board_does_not_export_stale_swig(live):
    obj, pcb, _, _, saved, runner = live
    obj.ipc_board_api.get_open_board_path.return_value = None
    obj.ipc_board_api._kicad.get_open_documents.return_value = []
    obj.board = MagicMock()
    obj.board.GetFileName.return_value = str(pcb.with_name("other.kicad_pcb"))
    obj.command_routes["export_dsn"] = FreeroutingCommands(obj.board).export_dsn
    assert not obj.handle_command("export_dsn", {})["success"]
    runner.assert_not_called()


def test_kicad10_preserves_file_handler(live):
    obj, pcb, _, snapshot, saved, runner = live
    obj.ipc_backend.running_kicad_version.return_value = (10, 0, 9)
    obj.board = MagicMock()
    obj.board.GetFileName.return_value = str(pcb)
    result = obj.handle_command("export_dsn", {})
    assert result["success"] and result["source"] == "saved", result
    saved.assert_called_once()
    runner.assert_not_called()
    snapshot.save_as.assert_not_called()


def test_saved_without_swig(live, monkeypatch):
    _, pcb, _, _, _, runner = live
    monkeypatch.setitem(sys.modules, "pcbnew", None)

    def saved_cli(cmd, **kwargs):
        assert Path(cmd[-1]).read_bytes() == b"saved"
        Path(cmd[cmd.index("-o") + 1]).write_bytes(DSN.encode())
        return NS(returncode=0)

    runner.side_effect = saved_cli
    obj = live[0]
    obj.session_backend = None
    obj.use_ipc = False
    obj.command_routes["export_dsn"] = FreeroutingCommands().export_dsn
    obj._handle_open_board = MagicMock(return_value={"success": False})
    result = obj.handle_command("export_dsn", {"boardPath": str(pcb)})
    obj._handle_open_board.assert_not_called()
    assert result["success"] and result["path"] == str(pcb.with_suffix(".dsn")), result


def test_home_folder_in_output_path(live, monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    result = live[0].handle_command("export_dsn", {"outputPath": "~/out.dsn"})
    assert result["success"], result
    assert Path(result["path"]) == home / "out.dsn" and (home / "out.dsn").is_file()
