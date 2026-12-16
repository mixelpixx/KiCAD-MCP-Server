"""Regressions found by a live MCP run against real KiCad 10.0.8 (15 Dec 2026).

Each test drives KiCADInterface.handle_command the way the MCP server does:
- project footprint libraries visible after open_project / open_board (#1)
- add_layer keeps an even copper-layer count, so the board still opens (#2)
- place_component_array accepts the schema's rows/columns/... names (#3)
- duplicate_component works on KiCad 10 (no PAD.Copy) and honours offset/count (#4)
- export_pcb_pdf/svg/dxf default the layer list; export_gerber_single says
  layers is required, and works on KiCad 10, which dropped `pcb export gerber` (#5)
- set_active_layer doesn't crash on the removed BOARD.SetActiveLayer (#6)
"""

import os
import sys
from pathlib import Path

import pytest

PYTHON_DIR = Path(__file__).parent.parent / "python"
sys.path.insert(0, str(PYTHON_DIR))

pytestmark = [pytest.mark.integration, pytest.mark.real_pcbnew, pytest.mark.linux]


@pytest.fixture(autouse=True)
def require_real_pcbnew() -> None:
    if os.environ.get("KICAD_USE_REAL_PCBNEW") != "1":
        pytest.skip("needs KICAD_USE_REAL_PCBNEW=1")


def _make_project(tmp_path: Path):
    """Project with a 2-layer board and a project-local footprint library."""
    import kicad_interface as ki
    import pcbnew

    k = ki.KiCADInterface()
    res = k.handle_command("create_project", {"name": "reg", "path": str(tmp_path)})
    assert res["success"], res
    proj = (
        Path(res["project"]["path"]) if res["project"].get("path") else tmp_path / "reg.kicad_pro"
    )
    board_path = Path(res["project"]["boardPath"])

    lib = board_path.parent / "reglib.pretty"
    io = pcbnew.PCB_IO_KICAD_SEXPR()
    io.CreateLibrary(str(lib))
    fp = pcbnew.FOOTPRINT(None)
    fp.SetFPID(pcbnew.LIB_ID("reglib", "PAD2"))
    for n, x in (("1", -1.0), ("2", 1.0)):
        pad = pcbnew.PAD(fp)
        pad.SetNumber(n)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetShape(pcbnew.PAD_SHAPE_RECT)
        pad.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(1), pcbnew.FromMM(1)))
        pad.SetLayerSet(pad.SMDMask())
        pad.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), 0))
        fp.Add(pad)
    io.FootprintSave(str(lib), fp)
    (board_path.parent / "fp-lib-table").write_text(
        '(fp_lib_table\n  (version 7)\n  (lib (name "reglib")(type "KiCad")'
        '(uri "${KIPRJMOD}/reglib.pretty")(options "")(descr ""))\n)\n',
        encoding="utf-8",
    )
    pro = next(board_path.parent.glob("*.kicad_pro"))
    return k, pro, board_path


def _place(k, ref, x=10.0, y=10.0):
    return k.handle_command(
        "place_component",
        {
            "componentId": "reglib:PAD2",
            "position": {"x": x, "y": y, "unit": "mm"},
            "reference": ref,
        },
    )


def test_project_footprint_library_visible_after_open_project(tmp_path: Path) -> None:
    k, pro, _ = _make_project(tmp_path)
    assert k.handle_command("open_project", {"filename": str(pro)})["success"]
    info = k.handle_command(
        "get_footprint_info", {"library_name": "reglib", "footprint_name": "PAD2"}
    )
    assert info.get("success") is not False and "not found" not in str(info).lower(), info
    assert _place(k, "R1")["success"]


def test_project_footprint_library_visible_after_open_board(tmp_path: Path) -> None:
    k, _, board = _make_project(tmp_path)
    assert k.handle_command("open_board", {"boardPath": str(board)})["success"]
    res = k.handle_command("list_library_footprints", {"library_name": "reglib"})
    assert "PAD2" in str(res), res
    assert _place(k, "R1")["success"]


def test_add_inner_layer_keeps_even_copper_count(tmp_path: Path) -> None:
    import pcbnew

    k, pro, board = _make_project(tmp_path)
    assert k.handle_command("open_project", {"filename": str(pro)})["success"]
    res = k.handle_command(
        "add_layer", {"name": "In1.Cu", "type": "signal", "position": "inner", "number": 1}
    )
    assert res["success"], res
    assert res["copperLayerCount"] % 2 == 0
    assert k.handle_command("save_board", {})["success"]
    reloaded = pcbnew.LoadBoard(str(board))
    assert reloaded is not None and reloaded.GetCopperLayerCount() == 4


def test_place_component_array_accepts_schema_names(tmp_path: Path) -> None:
    k, pro, _ = _make_project(tmp_path)
    assert k.handle_command("open_project", {"filename": str(pro)})["success"]
    res = k.handle_command(
        "place_component_array",
        {
            "componentId": "reglib:PAD2",
            "startPosition": {"x": 10, "y": 10, "unit": "mm"},
            "rows": 2,
            "columns": 2,
            "rowSpacing": 3,
            "columnSpacing": 4,
            "startReference": "C5",
        },
    )
    assert res["success"], res
    refs = {fp.GetReference() for fp in k.board.GetFootprints()}
    assert {"C5", "C6", "C7", "C8"} <= refs


def test_duplicate_component_offset_and_count(tmp_path: Path) -> None:
    k, pro, _ = _make_project(tmp_path)
    assert k.handle_command("open_project", {"filename": str(pro)})["success"]
    assert _place(k, "R1", 10, 10)["success"]
    res = k.handle_command(
        "duplicate_component",
        {
            "reference": "R1",
            "offset": {"x": 0, "y": 5, "unit": "mm"},
            "count": 2,
            "newReference": "R10",
        },
    )
    assert res["success"], res
    by_ref = {fp.GetReference(): fp for fp in k.board.GetFootprints()}
    assert "R10" in by_ref and len(res["components"]) == 2
    src, dup = by_ref["R1"], by_ref["R10"]
    assert dup.m_Uuid.AsString() != src.m_Uuid.AsString()
    assert dup.GetPosition().y - src.GetPosition().y == 5_000_000
    assert len(list(dup.Pads())) == 2


def test_set_active_layer_on_kicad10_board(tmp_path: Path) -> None:
    k, pro, _ = _make_project(tmp_path)
    assert k.handle_command("open_project", {"filename": str(pro)})["success"]
    res = k.handle_command("set_active_layer", {"layer": "B.Cu"})
    # No AttributeError from the removed BOARD.SetActiveLayer: either it is
    # recorded, or the reply explains that the active layer is editor state.
    assert "SetActiveLayer'" not in str(res) and "has no attribute" not in str(res), res
    assert res["success"] or "PCB editor" in res["message"], res


def test_pcb_plot_exports_default_layers(tmp_path: Path) -> None:
    from utils.kicad_cli import resolve_kicad_cli

    if not resolve_kicad_cli():
        pytest.skip("kicad-cli not installed")
    k, pro, _ = _make_project(tmp_path)
    assert k.handle_command("open_project", {"filename": str(pro)})["success"]
    for tool, name in (
        ("export_pcb_pdf", "b.pdf"),
        ("export_pcb_svg", "b.svg"),
        ("export_pcb_dxf", "b.dxf"),
    ):
        res = k.handle_command(tool, {"outputPath": str(tmp_path / name)})
        assert res["success"], (tool, res)
    res = k.handle_command("export_gerber_single", {"outputPath": str(tmp_path / "x.gbr")})
    assert res["success"] is False and "layers is required" in res["message"]
    out = tmp_path / "one.gbr"
    res = k.handle_command(
        "export_gerber_single", {"outputPath": str(out), "layers": ["F.Cu", "Edge.Cuts"]}
    )
    assert res["success"], res
    assert out.exists() and out.read_text(errors="ignore").startswith("%")
