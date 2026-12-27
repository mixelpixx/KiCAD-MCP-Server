"""Exercise the live plot routes independently of the SWIG file plotters."""

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from commands import ipc_plots
from utils.kicad_cli import resolve_kicad_cli

pytestmark = pytest.mark.unit

PCB = """(kicad_pcb
 (paper "A4")
 (layers (0 "F.Cu" signal "Top") (25 "Edge.Cuts" user))
 (footprint "R"
  (property "Reference" "R(1" (at 0 0))
  (property "Value" "10k" (hide yes))
 ))"""


@pytest.fixture
def live(monkeypatch):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock()
    board = iface.ipc_board_api._get_board.return_value
    board.document.board_filename = "test.kicad_pcb"
    snapshot = MagicMock()
    snapshot.save_as.side_effect = lambda name, include_project: Path(name).write_text(PCB)
    monkeypatch.setattr(
        "utils.ipc_snapshot._snapshot_board", lambda original: (MagicMock(), snapshot)
    )
    monkeypatch.setattr(ipc_plots, "resolve_kicad_cli", lambda: "kicad-cli")
    return iface, snapshot


@pytest.mark.parametrize("kind", ["svg", "pdf", "gerber"])
def test_live_plot_routes(live, tmp_path, monkeypatch, kind):
    iface, board = live
    command = "export_" + kind
    assert command in iface.FILE_ANSWERABLE_READS
    assert command not in iface._BOARD_READS_WITHOUT_IPC
    plot = getattr(iface, iface.IPC_CAPABLE_COMMANDS[command])
    calls = []

    def run(cli, source, mode, output, options):
        calls.append(source)
        if mode == "drill":
            assert "plot" in options
            (output / "holes.drl").write_text("holes")
            return
        assert options[options.index("--layers") + 1] == "F.Cu,Edge.Cuts"
        if mode == "gerbers":
            assert "--check-zones" in options
            assert "--use-drill-file-origin" in options
            for name in ("top.gbr", "edge.gbr", "job.gbrjob"):
                (output / name).write_text("plot")
        else:
            assert "--black-and-white" in options
            text = source.read_text()
            if mode == "svg":
                assert text.count("(hide yes)") == 2
            else:
                assert '(paper "A3")' in text
                assert options[options.index("--scale") + 1] == "0"
            output.write_text("plot")

    monkeypatch.setattr(ipc_plots, "_run", run)
    result = plot(
        dict(
            outputDir=str(tmp_path / "fab"),
            outputPath=str(tmp_path / "plot"),
            layers=["Top", "Edge.Cuts"],
            blackAndWhite=True,
            includeComponents=False,
            pageSize="A3",
            generateMapFile=True,
            useAuxOrigin=True,
        )
    )
    assert result["success"], result
    board.save_as.assert_called_once_with(str(calls[0]), include_project=True)
    assert len(set(calls)) == 1 and not calls[0].exists()
    if kind == "gerber":
        assert result["files"]["drill"] == ["holes.drl"]
        assert result["files"]["map"] == ["job.gbrjob"]
    else:
        assert Path(result["file"]["path"]).read_text() == "plot"


@pytest.mark.parametrize("layers", [["unknown"], ["F.Cu"], []])
def test_old_plot_is_not_success(live, tmp_path, monkeypatch, layers):
    iface, _ = live
    out = tmp_path / "old.pdf"
    out.write_text("old")
    run = MagicMock()
    monkeypatch.setattr(ipc_plots, "_run", run)
    result = iface._ipc_export_pdf({"outputPath": str(out), "layers": layers})
    assert not result["success"] and out.read_text() == "old"
    assert run.called == (layers != ["unknown"])


def test_no_saved_fallback_on_ipc_error(live):
    iface, _ = live
    iface.ipc_board_api._get_board.side_effect = TimeoutError()
    iface.ipc_board_api._kicad.get_open_documents.side_effect = TimeoutError()
    result = iface._ipc_export_gerber({})
    assert not result["success"] and not result.get("_no_open_document")


@pytest.mark.parametrize("alias", ["Edge.Cuts", "edge.cuts"])
def test_ambiguous_layer_rejected(alias):
    with pytest.raises(ValueError, match="Ambiguous"):
        ipc_plots._layers(PCB.replace("Top", alias), ["Edge.Cuts"])


def test_never_mix_old_and_new_fabrication_files(live, tmp_path):
    iface, board = live
    old = tmp_path / "old.drl"
    old.write_text("old")
    result = iface._ipc_export_gerber({"outputDir": str(tmp_path), "generateDrillFiles": False})
    assert not result["success"] and old.read_text() == "old"
    board.save_as.assert_not_called()


def test_drill_failure_does_not_publish_gerbers(live, tmp_path, monkeypatch):
    iface, _ = live
    target = tmp_path / "fab"
    target.mkdir()

    def run(cli, source, mode, output, options):
        if mode == "drill":
            raise RuntimeError("drill failed")
        (output / "top.gbr").write_text("plot")

    monkeypatch.setattr(ipc_plots, "_run", run)
    result = iface._ipc_export_gerber({"outputDir": str(target), "layers": ["Top"]})
    assert not result["success"] and result["errorDetails"] == "drill failed"
    assert not list(target.iterdir())


@pytest.mark.parametrize(
    "page,points",
    [("Letter", (792, 612)), ("Legal", (1008, 612)), ("Tabloid", (1224, 792)), (None, (1191, 842))],
)
def test_pdf_paper_with_real_cli(live, tmp_path, monkeypatch, page, points):
    # Earlier unit tests may have cached a mocked shutil.which result.
    # Probe again and use exactly that executable for this integration test.
    monkeypatch.setattr("utils.kicad_cli._cached_cli", None)
    cli = resolve_kicad_cli(force=True)
    if not cli:
        pytest.skip("kicad-cli not installed")
    monkeypatch.setattr(ipc_plots, "resolve_kicad_cli", lambda: cli)
    iface, snapshot = live
    pcb = """(kicad_pcb (version 20241229) (generator "pcbnew")
 (paper "A3")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
 (gr_rect (start 25 25) (end 365 200) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts")))"""
    snapshot.save_as.side_effect = lambda name, include_project: Path(name).write_text(pcb)
    out = tmp_path / "board.pdf"
    params = {"outputPath": str(out), "layers": ["Edge.Cuts"]}
    if page:
        params["pageSize"] = page
    result = iface._ipc_export_pdf(params)
    assert result["success"], result
    box = re.search(rb"/MediaBox\s*\[([^\]]+)\]", out.read_bytes())
    assert box
    assert tuple(map(float, box[1].split()[2:])) == pytest.approx(points, abs=1)
    assert result["file"]["pageSize"] == (page or "A3")


def test_large_board_cli_budget(tmp_path, monkeypatch):
    run = MagicMock(return_value=MagicMock(returncode=0))
    monkeypatch.setattr(ipc_plots.subprocess, "run", run)

    def timeout(kind):
        ipc_plots._run("kicad-cli", tmp_path / "board.kicad_pcb", kind, tmp_path, [])
        return run.call_args.kwargs["timeout"]

    assert timeout("gerbers") >= 300
    assert timeout("gerbers") + timeout("drill") + 60 < 600
