"""Tests for linking an imported Eagle board to its schematic without pcbnew
(commands/eagle_board_link.py)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.eagle_board_link import (  # noqa: E402
    _link_footprint,
    _rename_nets,
    eagle_rules,
    existing_library_ids,
    footprint_names,
    plan_nets,
    set_schematic_footprints,
    write_rules,
)
from utils.kicad_cli import resolve_kicad_cli  # noqa: E402

MIXFIX = Path(__file__).parent / "fixtures" / "eagle" / "mixfix"
_KICAD_CLI = resolve_kicad_cli()


def _fp(ref: str, pads: dict, name: str = "0603", layer: str = "F.Cu") -> str:
    """A footprint block as kicad-cli 10 writes it (tabs, nets by name)."""
    pad_txt = ""
    for num, net in pads.items():
        net_txt = f'\n\t\t\t(net "{net}")' if net else ""
        pad_txt += (
            f'\t\t(pad "{num}" smd rect\n\t\t\t(at 0 0 90)\n\t\t\t(size 1 1)\n'
            f'\t\t\t(layers "F.Cu"){net_txt}\n\t\t\t(uuid "pad-{ref}-{num}")\n\t\t)\n'
        )
    return (
        f'(footprint "{name}"\n\t\t(layer "{layer}")\n\t\t(uuid "fp-{ref}")\n'
        f"\t\t(at 10 20 90)\n"
        f'\t\t(property "Reference" "{ref}"\n\t\t\t(at 0 -1 90)\n\t\t\t(layer "F.SilkS")\n\t\t)\n'
        f'\t\t(property "Value" "{ref}"\n\t\t\t(at 0 1 90)\n\t\t\t(layer "F.Fab")\n\t\t)\n'
        f"\t\t(attr smd)\n{pad_txt}\t)"
    )


# ── Footprint library names ─────────────────────────────────────────────────
def test_package_names_from_two_libraries_get_suffixes() -> None:
    """Two Eagle libraries with a package called 0603 must not share one
    library footprint; a name used by one library stays as it is."""
    elements = {"R1": (0, "0603"), "R2": (0, "0603"), "C1": (1, "0603"), "U1": (2, "QFN")}
    board = {"R1": "0603", "R2": "0603", "C1": "0603", "U1": "QFN"}
    names = footprint_names(elements, board, ["rcl", "my lib", "ic"])
    assert names["R1"] == (0, "0603", "0603_rcl")
    assert names["R2"] == (0, "0603", "0603_rcl")
    assert names["C1"] == (1, "0603", "0603_my_lib")
    assert names["U1"] == (2, "QFN", "QFN")


def test_suffix_never_takes_an_existing_name() -> None:
    elements = {"R1": (0, "0603"), "C1": (1, "0603"), "X1": (2, "0603_rcl")}
    board = {"R1": "0603", "C1": "0603", "X1": "0603_rcl"}
    names = footprint_names(elements, board, ["rcl", "alt", "x"])
    assert names["X1"][2] == "0603_rcl"
    assert names["R1"][2] == "0603_rcl_2"
    assert names["C1"][2] == "0603_alt"


def test_library_kicad_cli_already_wrote_is_used(tmp_path: Path) -> None:
    """kicad-cli 11 writes <project>-import-fps.pretty and its fp-lib-table
    entry on pcb import: footprints pointing at it are kept; a bare name or a
    footprint missing from the library is not."""
    lib = tmp_path / "p-import-fps.pretty"
    lib.mkdir()
    for n in ("0603", "0603_1"):
        (lib / f"{n}.kicad_mod").write_text("(footprint)", encoding="utf-8")
    (tmp_path / "fp-lib-table").write_text(
        '(fp_lib_table\n  (version 7)\n  (lib (name "p-import-fps")(type "KiCad")'
        '(uri "${KIPRJMOD}/p-import-fps.pretty")(options "")(descr ""))\n)\n',
        encoding="utf-8",
    )
    board = {
        "R1": "p-import-fps:0603",
        "C1": "p-import-fps:0603_1",
        "U1": "p-import-fps:QFN3",  # not in the library
        "X1": "SOT3",  # bare name (kicad-cli 10)
        "Y1": "other:0603",  # library not in the table
    }
    assert existing_library_ids(str(tmp_path), board) == {
        "R1": "p-import-fps:0603",
        "C1": "p-import-fps:0603_1",
    }
    assert existing_library_ids(str(tmp_path / "missing"), board) == {}


# ── Nets ────────────────────────────────────────────────────────────────────
def test_nets_take_the_schematic_names() -> None:
    fps = [_fp("R1", {"1": "N$1", "2": "GND"}), _fp("C1", {"1": "N$1", "2": None})]
    sch = {("R1", "1"): "/IN", ("C1", "1"): "/IN", ("R1", "2"): "/GND", ("C1", "2"): "/GND"}
    renames, assign, conflicts = plan_nets(fps, sch)
    assert renames == {"N$1": "/IN", "GND": "/GND"}
    assert assign == {("C1", "2"): "/GND"}  # pad with no net on the board
    assert conflicts == []


def test_rename_refused_when_the_name_belongs_to_another_net() -> None:
    """Board net A would take the name X, but the board net already called X
    has pads the schematic puts on two different nets: no merge."""
    fps = [
        _fp("R1", {"1": "A", "2": "X"}),
        _fp("R2", {"1": "A", "2": "X"}),
    ]
    sch = {("R1", "1"): "X", ("R2", "1"): "X", ("R1", "2"): "P", ("R2", "2"): "Q"}
    renames, _assign, conflicts = plan_nets(fps, sch)
    assert "A" not in renames
    assert {"board_net": "A", "schematic_net": "X", "reason": "name in use"} in conflicts
    assert {"board_net": "X", "schematic_nets": ["P", "Q"]} in conflicts


def test_names_can_swap_and_nets_the_schematic_joins_merge() -> None:
    fps = [_fp("R1", {"1": "A", "2": "B"}), _fp("R2", {"1": "C", "2": "D"})]
    sch = {("R1", "1"): "B", ("R1", "2"): "A", ("R2", "1"): "M", ("R2", "2"): "M"}
    renames, _assign, conflicts = plan_nets(fps, sch)
    assert renames == {"A": "B", "B": "A", "C": "M", "D": "M"}
    assert conflicts == []
    text = '(net "A") (net "B") (net_name "A") (net "C")'
    assert _rename_nets(text, renames) == '(net "B") (net "A") (net_name "B") (net "M")'


# ── Footprint link ──────────────────────────────────────────────────────────
def test_footprint_gets_lib_id_link_value_and_fields() -> None:
    blk = _fp("U1", {"1": "VIN"}, name="QFN3")
    props = {"Reference": "U1", "Value": "CHIP", "MPN": "CHIP123", "Footprint": "x"}
    new = _link_footprint(blk, "proj:QFN3", "1234", "proj.kicad_sch", props)
    assert new.startswith('(footprint "proj:QFN3"')
    assert '(property "Value" "CHIP"' in new
    assert '(path "/1234")' in new and '(sheetfile "proj.kicad_sch")' in new
    mpn = re.search(r'\(property "MPN" "CHIP123"\n(.*?)\n\t\t\)', new, re.S)
    assert mpn and "(hide yes)" in mpn.group(1) and "(at 0 0 90)" in mpn.group(1)
    # the link goes after the properties, before the attributes and pads
    assert new.index("(path ") < new.index("(attr smd)") < new.index("(pad ")
    # linking twice changes nothing more
    assert _link_footprint(new, "proj:QFN3", "1234", "proj.kicad_sch", props) == new


def test_schematic_footprint_fields_are_set_by_reference(tmp_path: Path) -> None:
    sch = tmp_path / "a.kicad_sch"
    sch.write_text(
        '(kicad_sch\n\t(lib_symbols\n\t\t(symbol "x:R"\n\t\t\t(property "Footprint" "lib")\n\t\t)\n\t)\n'
        '\t(symbol\n\t\t(lib_id "x:R")\n\t\t(property "Reference" "R1")\n'
        '\t\t(property "Footprint" "0603")\n\t)\n'
        '\t(symbol\n\t\t(lib_id "x:R")\n\t\t(property "Reference" "R2")\n'
        '\t\t(property "Footprint" "0603")\n\t)\n)\n',
        encoding="utf-8",
    )
    assert set_schematic_footprints(str(sch), {"R1": "p:0603_rcl"}) == 1
    text = sch.read_text(encoding="utf-8")
    assert '(property "Footprint" "p:0603_rcl")' in text
    assert '(property "Footprint" "0603")' in text  # R2 untouched
    assert '(property "Footprint" "lib")' in text  # library symbol untouched


# ── Design rules ────────────────────────────────────────────────────────────
def test_eagle_rules_into_the_project(tmp_path: Path) -> None:
    rules = eagle_rules(str(MIXFIX.with_suffix(".brd")))
    assert rules == {"clearance": 0.2032, "track": 0.1524, "drill": 0.3, "edge": 0.3}
    from utils.kicad_project import write_kicad_pro

    pro = tmp_path / "p.kicad_pro"
    write_kicad_pro(str(pro))
    assert write_rules(str(pro), rules)
    data = json.loads(pro.read_text(encoding="utf-8"))
    r = data["board"]["design_settings"]["rules"]
    assert r["min_clearance"] == 0.2032 and r["min_track_width"] == 0.1524
    assert r["min_through_hole_diameter"] == 0.3 and r["min_copper_edge_clearance"] == 0.3
    default = next(c for c in data["net_settings"]["classes"] if c["name"] == "Default")
    assert default["clearance"] == 0.2032


# ── End to end ──────────────────────────────────────────────────────────────
def _kicad_cli_major() -> int:
    if _KICAD_CLI is None:
        return 0
    out = subprocess.run(
        [str(_KICAD_CLI), "version"], capture_output=True, text=True, stdin=subprocess.DEVNULL
    ).stdout
    m = re.match(r"\s*(\d+)", out)
    return int(m.group(1)) if m else 0


@pytest.mark.integration
@pytest.mark.skipif(_kicad_cli_major() < 10, reason="needs kicad-cli 10 (pcb import, file format)")
def test_import_mixfix_links_board_to_schematic(tmp_path: Path) -> None:
    """kicad-cli import of mixfix: after linking, DRC with schematic parity is
    clean, every footprint matches its library copy (C1 is rotated, IC1 is on
    the bottom), the two 0603 packages are two library footprints, net names
    (zone included) are the schematic's, and ERC finds nothing."""
    from commands.eagle import EagleCommands

    res = EagleCommands().import_eagle_project(
        {
            "board_file": str(MIXFIX.with_suffix(".brd")),
            "schematic_file": str(MIXFIX.with_suffix(".sch")),
            "output_dir": str(tmp_path),
        }
    )
    link = res["board_link"]
    assert link["footprints_linked"] == 4 and link["footprints_without_library"] == []
    assert link["drc"]["schematic_parity_total"] == 0, link["drc"]
    assert link["drc"]["violations"] == {}, link["drc"]
    assert link["drc"]["unconnected_items"] == 0
    assert res["erc"]["errors"] == 0 and res["erc"]["warnings"] == 0, res["erc"]

    pretty = tmp_path / "mixfix.pretty"
    assert sorted(p.name for p in pretty.iterdir()) == [
        "0603_alt.kicad_mod",
        "0603_rcl.kicad_mod",
        "QFN3.kicad_mod",
        "SOT3.kicad_mod",
    ]
    board = (tmp_path / "mixfix.kicad_pcb").read_text(encoding="utf-8")
    nets = set(re.findall(r'\(net "([^"]*)"\)', board))
    assert nets == {"/GND", "/VIN", "/N$2", "Net-(U1-OUT)"}
    zone = re.search(r"\(zone\b.*?\n\t\)", board, re.S)
    assert zone and '(net "/GND")' in zone.group(0) and "(filled_polygon" in zone.group(0)
    sch = (tmp_path / "mixfix.kicad_sch").read_text(encoding="utf-8")
    assert '"mixfix:0603_alt"' in sch and '"mixfix:0603_rcl"' in sch


@pytest.mark.integration
@pytest.mark.skipif(_kicad_cli_major() < 10, reason="needs kicad-cli 10 (pcb import, file format)")
def test_board_with_a_kicad_cli_library_keeps_it(tmp_path: Path) -> None:
    """What kicad-cli 11 writes, imitated on kicad-cli 10: the board's
    footprints already point at <project>-import-fps (0603 and 0603_1 for the
    two Eagle 0603 packages).  Linking keeps that library, builds no second
    one, and still gets parity, the library check and ERC clean."""
    import shutil

    from commands.eagle import EagleCommands
    from commands.eagle_board_link import _blocks, _fp_ref, link_board, write_fp_lib_table

    params = {
        "board_file": str(MIXFIX.with_suffix(".brd")),
        "schematic_file": str(MIXFIX.with_suffix(".sch")),
    }
    # footprints that match the board: the library linking builds on kicad-cli 10
    ref_dir = tmp_path / "ref"
    EagleCommands().import_eagle_project({**params, "output_dir": str(ref_dir)})
    # a fresh import, made to look like kicad-cli 11's
    out = tmp_path / "k11"
    res = EagleCommands().import_eagle_project(
        {**params, "output_dir": str(out), "link_board": False}
    )
    k11_names = {"0603_rcl": "0603", "0603_alt": "0603_1", "QFN3": "QFN3", "SOT3": "SOT3"}
    lib = out / "mixfix-import-fps.pretty"
    lib.mkdir()
    for src, dst in k11_names.items():
        mod = (ref_dir / "mixfix.pretty" / f"{src}.kicad_mod").read_text(encoding="utf-8")
        mod = mod.replace(f'(footprint "{src}"', f'(footprint "{dst}"', 1)
        (lib / f"{dst}.kicad_mod").write_text(mod, encoding="utf-8")
    write_fp_lib_table(str(out), "mixfix-import-fps")
    by_ref = {"R1": "0603", "C1": "0603_1", "U1": "QFN3", "IC1": "SOT3"}
    pcb = Path(res["pcb_path"])
    board = pcb.read_text(encoding="utf-8")
    for blk in list(_blocks(board, '(footprint "')):
        new = re.sub(
            r'^\(footprint "[^"]*"', f'(footprint "mixfix-import-fps:{by_ref[_fp_ref(blk)]}"', blk
        )
        board = board.replace(blk, new, 1)
    pcb.write_text(board, encoding="utf-8")
    shutil.rmtree(ref_dir)

    link = link_board(str(pcb), res["sch_path"], params["board_file"], "mixfix", str(_KICAD_CLI))
    assert link["footprint_library"] == ["mixfix-import-fps"]
    assert link["footprints_without_library"] == []
    assert not (out / "mixfix.pretty").exists()
    assert "mixfix.pretty" not in (out / "fp-lib-table").read_text(encoding="utf-8")
    assert link["drc"]["schematic_parity_total"] == 0, link["drc"]
    assert link["drc"]["violations"] == {}, link["drc"]
    sch = Path(res["sch_path"]).read_text(encoding="utf-8")
    assert '"mixfix-import-fps:0603_1"' in sch and '"mixfix-import-fps:QFN3"' in sch
    erc = subprocess.run(
        [str(_KICAD_CLI), "sch", "erc", "--severity-all", "--format", "json"]
        + ["-o", str(out / "erc.json"), res["sch_path"]],
        capture_output=True,
        stdin=subprocess.DEVNULL,
    )
    assert erc.returncode == 0
    sheets = json.loads((out / "erc.json").read_text(encoding="utf-8"))["sheets"]
    assert [v for s in sheets for v in s["violations"]] == []
