"""Tests for Eagle → KiCad schematic import (commands/eagle.py)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.eagle import (  # noqa: E402
    EagleCommands,
    _count_dangling_wires,
    _prune_dangling_wires,
    _trim_wires,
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
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch), fp_lib="mp")
    text = sch.read_text(encoding="utf-8")
    assert '(pin "1_B"' in text and '(number "1_B"' in text
    assert "1 1_B" not in text and "1_1_B" not in text


def test_value_footprint_and_attributes(tmp_path: Path) -> None:
    """No-value parts take the deviceset name (as Eagle shows), the Footprint
    field is <fp_lib>:<package>, and library attributes become fields."""
    parts, instances, net_wires, net_labels, junctions = _multipad(tmp_path)
    assert parts["U1"].package == "QFN"
    assert parts["U1"].attrs == {"MPN": "CHIP123", "MANUFACTURER": "ACME"}
    sch = tmp_path / "mp.kicad_sch"
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch), fp_lib="mp")
    text = sch.read_text(encoding="utf-8")
    assert '(property "Value" "HDR-2PIN"' in text  # not the gate symbol name "M"
    assert '(property "Footprint" "mp:QFN"' in text
    assert '(property "MPN" "CHIP123"' in text


def test_multi_gate_symbols_added_to_library(tmp_path: Path) -> None:
    """Combined multi-gate symbols live in the schematic's lib_symbols; they
    must also be written to the project library or ERC reports them missing."""
    from commands.eagle_board_fix import append_missing_lib_symbols

    parts, instances, net_wires, net_labels, junctions = _multipad(tmp_path)
    sch = tmp_path / "mp.kicad_sch"
    generate_kicad_sch(parts, instances, net_wires, net_labels, junctions, str(sch), fp_lib="mp")
    lib = tmp_path / "mp_eagle.kicad_sym"
    uniq = {i.sym_geom.kicad_id: i.sym_geom for i in instances if i.sym_geom}
    generate_sym_lib(list(uniq.values()), str(lib))
    assert append_missing_lib_symbols(str(sch), str(lib)) >= 1
    assert '(symbol "X1"' in lib.read_text(encoding="utf-8")
    assert append_missing_lib_symbols(str(sch), str(lib)) == 0  # idempotent
