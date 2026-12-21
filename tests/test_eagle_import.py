"""Tests for Eagle → KiCad schematic import (commands/eagle.py)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.eagle import (  # noqa: E402
    EagleCommands,
    _count_dangling_wires,
    _default_value,
    _EaglePart,
    _prune_dangling_wires,
    _trim_wires,
    append_missing_lib_symbols,
    generate_kicad_sch,
    generate_sym_lib,
    parse_eagle_schematic,
)
from utils.kicad_cli import resolve_kicad_cli  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "eagle" / "minimal.sch"

# Gate cli-dependent tests on the same resolver the importer uses, so they run
# on any discoverable install (registry / Program Files / custom roots), not
# only the hardcoded Program Files path.
_KICAD_CLI = resolve_kicad_cli()


def test_parse_minimal_eagle_fixture() -> None:
    parts, instances, net_wires, net_labels, junctions = parse_eagle_schematic(str(FIXTURE))
    assert "R1" in parts
    assert len(instances) == 1
    assert len(net_wires) >= 2
    assert len(net_labels) >= 2
    assert junctions == []


def test_generate_kicad_sch_from_minimal_fixture(tmp_path: Path) -> None:
    parts, instances, net_wires, net_labels, junctions = parse_eagle_schematic(str(FIXTURE))
    out = tmp_path / "minimal.kicad_sch"
    sch_uuid, dangling = generate_kicad_sch(
        parts, instances, net_wires, net_labels, junctions, str(out)
    )
    assert sch_uuid
    assert dangling == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith(
        '(kicad_sch (version 20260101) (generator "eeschema")' ' (generator_version "10.0")'
    )
    assert "eagle_import:" in text
    assert "(symbol (lib_id" in text
    assert "(wire" in text
    assert "(label" in text


def test_generate_sym_lib_uses_supported_format_version(tmp_path: Path) -> None:
    _, instances, _, _, _ = parse_eagle_schematic(str(FIXTURE))
    unique_symbols = {
        inst.sym_geom.kicad_id: inst.sym_geom for inst in instances if inst.sym_geom is not None
    }
    out = tmp_path / "eagle_import.kicad_sym"

    generate_sym_lib(list(unique_symbols.values()), str(out))

    text = out.read_text(encoding="utf-8")
    # No project here, so the header is the safe KiCad 9 fallback (PR #535).
    assert text.startswith("(kicad_symbol_lib (version 20241209)")
    assert "20250114" not in text


def test_trim_and_prune_remove_isolated_stub() -> None:
    conn = {(0.0, 0.0), (10.0, 0.0)}
    wires = [(0.0, 0.0, 10.0, 0.0), (10.0, 0.0, 15.0, 0.0)]
    trimmed = _trim_wires(wires, conn)
    pruned = _prune_dangling_wires(trimmed, conn)
    assert _count_dangling_wires(pruned, conn) == 0
    assert len(pruned) == 1


@pytest.mark.skipif(_KICAD_CLI is None, reason="KiCad CLI not installed")
def test_minimal_fixture_exports_pdf(tmp_path: Path) -> None:
    parts, instances, net_wires, net_labels, junctions = parse_eagle_schematic(str(FIXTURE))
    sch = tmp_path / "minimal.kicad_sch"
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch))
    from utils.sexpr_format import prettify

    sch.write_text(prettify(sch.read_text(encoding="utf-8")), encoding="utf-8")
    pdf = tmp_path / "out.pdf"
    import subprocess

    result = subprocess.run(
        [str(_KICAD_CLI), "sch", "export", "pdf", "--output", str(pdf), str(sch)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stderr
    assert pdf.exists()


@pytest.mark.skipif(_KICAD_CLI is None, reason="KiCad CLI not installed")
def test_import_result_reports_ground_truth_erc(tmp_path: Path) -> None:
    """The result's erc block must reflect what kicad-cli actually measures.

    The internal dangling_wires count runs against the importer's own
    connection model, which can accept endpoints eeschema does not — it once
    reported 0 while real ERC flagged wire_dangling errors. The erc block
    exists so callers get KiCad's numbers, not the model's.
    """
    ec = EagleCommands()
    parts, instances, net_wires, net_labels, junctions = parse_eagle_schematic(str(FIXTURE))
    sch = tmp_path / "minimal.kicad_sch"
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch))
    from utils.sexpr_format import prettify

    sch.write_text(prettify(sch.read_text(encoding="utf-8")), encoding="utf-8")

    report = ec._erc_check(str(sch))
    assert report is not None, "ERC must run when kicad-cli is resolvable"
    assert report["ran"] is True
    assert set(report) == {"ran", "errors", "warnings", "wire_dangling"}
    assert isinstance(report["errors"], int)
    assert isinstance(report["wire_dangling"], int)
    # The report file is cleaned up after parsing.
    assert not Path(str(sch) + ".erc.rpt").exists()


# ── Multi-pad pins, default values, footprints, attributes ──────────────────
_MULTIPAD_SCH = """<?xml version="1.0" encoding="utf-8"?>
<eagle version="7.7.0"><drawing><layers/><schematic><libraries>
<library name="lib">
<packages><package name="QFN"/><package name="HDR"/></packages>
<symbols>
<symbol name="CHIP"><pin name="VIN" x="-7.62" y="0" length="short"/>
<pin name="SW" x="7.62" y="0" length="short" rot="R180"/></symbol>
<symbol name="M"><pin name="P" x="0" y="0" length="short"/></symbol>
</symbols>
<devicesets>
<deviceset name="CHIP" prefix="U"><gates><gate name="G$1" symbol="CHIP" x="0" y="0"/></gates>
<devices><device name="" package="QFN"><connects>
<connect gate="G$1" pin="VIN" pad="1 1_B"/><connect gate="G$1" pin="SW" pad="2"/>
</connects><technologies><technology name="">
<attribute name="MPN" value="CHIP123"/><attribute name="MANUFACTURER" value="ACME"/>
</technology></technologies></device></devices></deviceset>
<deviceset name="HDR-2PIN" prefix="X"><gates><gate name="-1" symbol="M" x="0" y="0"/>
<gate name="-2" symbol="M" x="0" y="-2.54"/></gates>
<devices><device name="" package="HDR"><connects>
<connect gate="-1" pin="P" pad="1"/><connect gate="-2" pin="P" pad="2"/>
</connects><technologies><technology name=""/></technologies></device></devices></deviceset>
</devicesets></library></libraries>
<parts><part name="U1" library="lib" deviceset="CHIP" device=""/>
<part name="X1" library="lib" deviceset="HDR-2PIN" device=""/></parts>
<sheets><sheet><instances>
<instance part="U1" gate="G$1" x="50.8" y="50.8"/>
<instance part="X1" gate="-1" x="25.4" y="50.8"/>
<instance part="X1" gate="-2" x="25.4" y="45.72"/>
</instances><nets/></sheet></sheets></schematic></drawing></eagle>
"""


def _multipad(tmp_path: Path):
    src = tmp_path / "mp.sch"
    src.write_text(_MULTIPAD_SCH, encoding="utf-8")
    return parse_eagle_schematic(str(src))


def test_multi_pad_pin_becomes_one_pin_per_pad(tmp_path: Path) -> None:
    """Eagle pad="1 1_B" must give KiCad pins "1" and "1_B" (the pads kicad-cli
    puts on the board), not a single pin "1 1_B" / "1_1_B"."""
    parts, instances, net_wires, net_labels, junctions = _multipad(tmp_path)
    sg = parts["U1"].sym_geom
    vin = next(i for i, p in enumerate(sg.pins) if p.name == "VIN")
    assert sg.pin_numbers("VIN", vin) == ["1", "1_B"]
    sch = tmp_path / "mp.kicad_sch"
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch))
    text = sch.read_text(encoding="utf-8")
    assert '(pin "1_B"' in text and '(number "1_B"' in text
    assert "1 1_B" not in text and "1_1_B" not in text


def test_value_footprint_and_attributes(tmp_path: Path) -> None:
    """No-value parts take the device name Eagle shows, the Footprint field is
    the footprint the board has for that reference, and library attributes
    become fields."""
    parts, instances, net_wires, net_labels, junctions = _multipad(tmp_path)
    assert parts["U1"].package == "QFN"
    assert parts["U1"].attrs == {"MPN": "CHIP123", "MANUFACTURER": "ACME"}
    sch = tmp_path / "mp.kicad_sch"
    generate_kicad_sch(
        parts, instances, net_wires, net_labels, junctions, str(sch), footprints={"U1": "QFN"}
    )
    text = sch.read_text(encoding="utf-8")
    assert '(property "Value" "HDR-2PIN"' in text  # not the gate symbol name "M"
    assert '(property "Footprint" "QFN"' in text
    assert '(property "Footprint" ""' in text  # X1 is not in the board map
    assert '(property "MPN" "CHIP123"' in text


def test_multi_gate_symbols_added_to_library(tmp_path: Path) -> None:
    """Combined multi-gate symbols live in the schematic's lib_symbols; they
    must also be written to the project library or ERC reports them missing."""
    parts, instances, net_wires, net_labels, junctions = _multipad(tmp_path)
    sch = tmp_path / "mp.kicad_sch"
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch))
    lib = tmp_path / "mp_eagle.kicad_sym"
    uniq = {i.sym_geom.kicad_id: i.sym_geom for i in instances if i.sym_geom}
    generate_sym_lib(list(uniq.values()), str(lib))
    assert append_missing_lib_symbols(str(sch), str(lib)) >= 1
    assert '(symbol "X1"' in lib.read_text(encoding="utf-8")
    assert append_missing_lib_symbols(str(sch), str(lib)) == 0  # idempotent


def _part(ds: str, device: str = "", technology: str = "") -> _EaglePart:
    import xml.etree.ElementTree as ET

    return _EaglePart(
        ET.fromstring(
            f'<part name="X" library="l" deviceset="{ds}" device="{device}"'
            f' technology="{technology}"/>'
        )
    )


@pytest.mark.parametrize(
    "ds, device, technology, expected",
    [
        ("74*00", "N", "LS", "74LS00N"),  # technology at '*', device appended
        ("R-EU_", "R0603", "", "R-EU_R0603"),
        ("SH-8PIN", "", "", "SH-8PIN"),
        ("BC547", "", "B", "BC547B"),  # no '*': technology appended
        ("TL07?", "2", "", "TL072"),  # device at '?'
        ("*-?-X", "SO8", "HC", "HC-SO8-X"),
    ],
)
def test_default_value_follows_eagle_device_naming(ds, device, technology, expected) -> None:
    """Eagle names a device: technology at '*' (else appended), then the
    package variant at '?' (else appended)."""
    assert _default_value(_part(ds, device, technology)) == expected


# ── Nets Eagle connects by name alone ───────────────────────────────────────
MIXFIX = Path(__file__).parent / "fixtures" / "eagle" / "mixfix"


def test_named_and_split_nets_get_labels() -> None:
    """A user-named net with no <label> (GND) and each segment of a net split
    into segments (N$2) get a label; a one-segment N$ net and a segment that
    already has a label do not."""
    _, _, _, net_labels, _ = parse_eagle_schematic(str(MIXFIX.with_suffix(".sch")))
    names = sorted(lab[0] for lab in net_labels)
    assert names == ["GND", "N$2", "N$2", "VIN"]
    assert all(len(lab) == 4 for lab in net_labels)  # all local labels


_POWER_SCH = """<?xml version="1.0" encoding="utf-8"?>
<eagle version="9.6.2"><drawing><layers/><schematic><libraries>
<library name="supply1"><symbols>
<symbol name="GND"><pin name="GND" x="0" y="0" visible="off" length="short" direction="sup" rot="R90"/></symbol>
</symbols><devicesets>
<deviceset name="GND" prefix="SUPPLY"><gates><gate name="1" symbol="GND" x="0" y="0"/></gates>
<devices><device name=""><technologies><technology name=""/></technologies></device></devices></deviceset>
</devicesets></library>
<library name="l"><symbols>
<symbol name="R"><pin name="1" x="-5.08" y="0" length="short"/><pin name="2" x="5.08" y="0" length="short" rot="R180"/></symbol>
</symbols><devicesets>
<deviceset name="R" prefix="R"><gates><gate name="G$1" symbol="R" x="0" y="0"/></gates>
<devices><device name=""><connects><connect gate="G$1" pin="1" pad="1"/><connect gate="G$1" pin="2" pad="2"/></connects>
<technologies><technology name=""/></technologies></device></devices></deviceset>
</devicesets></library></libraries>
<parts><part name="SUPPLY1" library="supply1" deviceset="GND" device=""/>
<part name="R1" library="l" deviceset="R" device="" value="1k"/>
<part name="R2" library="l" deviceset="R" device="" value="1k"/></parts>
<sheets><sheet><instances>
<instance part="SUPPLY1" gate="1" x="20.32" y="45.72"/>
<instance part="R1" gate="G$1" x="12.7" y="50.8"/>
<instance part="R2" gate="G$1" x="12.7" y="30.48"/>
</instances><nets>
<net name="GND" class="0">
<segment><pinref part="SUPPLY1" gate="1" pin="GND"/><pinref part="R1" gate="G$1" pin="2"/>
<wire x1="17.78" y1="50.8" x2="20.32" y2="50.8" width="0.1524" layer="91"/>
<wire x1="20.32" y1="50.8" x2="20.32" y2="45.72" width="0.1524" layer="91"/></segment>
<segment><pinref part="R2" gate="G$1" pin="2"/>
<wire x1="17.78" y1="30.48" x2="25.4" y2="30.48" width="0.1524" layer="91"/></segment>
</net></nets></sheet></sheets></schematic></drawing></eagle>
"""


def test_segment_of_power_net_gets_global_label(tmp_path: Path) -> None:
    """A GND segment without a supply symbol must join the supply symbol's
    global GND net, so it gets a global label (a local one would be /GND)."""
    src = tmp_path / "pwr.sch"
    src.write_text(_POWER_SCH, encoding="utf-8")
    parts, instances, net_wires, net_labels, junctions = parse_eagle_schematic(str(src))
    assert [lab[0] for lab in net_labels] == ["GND"]
    assert net_labels[0][4] == "global"
    sch = tmp_path / "pwr.kicad_sch"
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch))
    text = sch.read_text(encoding="utf-8")
    assert '(global_label "GND"' in text
    assert '(label "GND"' not in text


def _kicad_cli_major() -> int:
    if _KICAD_CLI is None:
        return 0
    import re
    import subprocess

    out = subprocess.run(
        [str(_KICAD_CLI), "version"], capture_output=True, text=True, stdin=subprocess.DEVNULL
    ).stdout
    m = re.match(r"\s*(\d+)", out)
    return int(m.group(1)) if m else 0


@pytest.mark.integration
@pytest.mark.skipif(_kicad_cli_major() < 10, reason="needs kicad-cli 10 (pcb import, file format)")
def test_import_mixfix_schematic_matches_board(tmp_path: Path) -> None:
    """End to end with kicad-cli: the imported schematic's netlist keeps the
    Eagle net names and connections, shows Eagle's values, and its Footprint
    fields are the footprints kicad-cli put on the board."""
    import subprocess
    import xml.etree.ElementTree as ET

    from commands.eagle import board_footprints

    res = EagleCommands().import_eagle_project(
        {
            "board_file": str(MIXFIX.with_suffix(".brd")),
            "schematic_file": str(MIXFIX.with_suffix(".sch")),
            "output_dir": str(tmp_path),
            "link_board": False,  # board linking: tests/test_eagle_board_link.py
        }
    )
    assert res["sch_path"] and res["pcb_path"], res
    assert res["erc"]["ran"] and res["erc"]["errors"] == 0, res["erc"]
    assert "board_link" not in res
    net_xml = tmp_path / "net.xml"
    subprocess.run(
        [str(_KICAD_CLI), "sch", "export", "netlist", "--format", "kicadxml"]
        + ["-o", str(net_xml), res["sch_path"]],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        check=True,
    )
    root = ET.parse(net_xml).getroot()
    nets = {
        n.get("name"): sorted((x.get("ref"), x.get("pin")) for x in n.iter("node"))
        for n in root.iter("net")
    }
    assert nets["/GND"] == [("C1", "2"), ("R1", "2")]  # named net, no label in Eagle
    assert nets["/VIN"] == [("C1", "1"), ("U1", "1"), ("U1", "1_B")]
    assert nets["/N$2"] == [("IC1", "1"), ("IC1", "2")]  # two segments, one net
    values = {c.get("ref"): c.findtext("value") for c in root.iter("comp")}
    assert values["IC1"] == "74LS00N"
    fields = {c.get("ref"): c.findtext("footprint") for c in root.iter("comp")}
    assert fields == board_footprints(res["pcb_path"])
    # kicad-cli 10 names board footprints by bare package name; kicad-cli 11
    # writes a project library itself (<project>-import-fps:0603, ...:0603_1
    # for a package name two Eagle libraries share), so compare the name part.
    names = {ref: fp.split(":")[-1] for ref, fp in fields.items()}
    assert names["U1"] == "QFN3" and names["IC1"] == "SOT3"
    assert {names["R1"], names["C1"]} <= {"0603", "0603_1"}
