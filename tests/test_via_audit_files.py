"""Audit saved board snapshots without a KiCad installation or editor session."""

import math
import sys

import pytest
from utils.via_audit import audit_via_nets, read_vias


@pytest.fixture(autouse=True)
def no_swig(monkeypatch):
    monkeypatch.setitem(sys.modules, "pcbnew", None)


@pytest.mark.parametrize("field", ["x", "y", "drill"])
@pytest.mark.parametrize("bad", ['"1"', "(1)", "nan", "inf"])
def test_reject_invalid_measurement_before_scaling(tmp_path, monkeypatch, field, bad):
    class CheckedScale:
        def __rmul__(self, value):
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise AssertionError("Invalid measurement reached scaling")
            return value * 10

    monkeypatch.setattr("utils.via_audit.IU_PER_MM", CheckedScale())
    values = {"x": "1", "y": "2", "drill": "0.3", field: bad}
    board = tmp_path / "bad.kicad_pcb"
    board.write_text(
        '(kicad_pcb (via (at {x} {y}) (drill {drill}) (layers "F.Cu" "B.Cu") (uuid a)))'.format(
            **values
        )
    )
    with pytest.raises(ValueError):
        read_vias(str(board))


@pytest.mark.parametrize("value", ["", '("GND")', '"GND" 1', "GND", "1.0", "7"])
def test_reject_invalid_via_net(tmp_path, value):
    board = tmp_path / "bad.kicad_pcb"
    board.write_text(f'(kicad_pcb (via (at 1 2) (layers "F.Cu" "B.Cu") (net {value}) (uuid a)))')
    with pytest.raises(ValueError, match="net"):
        read_vias(str(board))


@pytest.mark.parametrize("entry", ["1", '1 "GND" 2', '"1" "GND"', "1 GND", "1 2", '1 ("GND")'])
def test_reject_invalid_legacy_net_entry(tmp_path, entry):
    board = tmp_path / "bad.kicad_pcb"
    board.write_text(f"(kicad_pcb (net {entry}))")
    with pytest.raises(ValueError, match="net"):
        read_vias(str(board))


def test_whitespace_before_child_keywords(tmp_path):
    board = tmp_path / "spaced.kicad_pcb"
    board.write_text(
        '(kicad_pcb ( layers (0 "F.Cu" signal "Top")) (\nnet 1 "GND")'
        ' ( via (at 1 2) (layers "F.Cu" "B.Cu") (net 1) (uuid a)))'
    )
    (via,) = read_vias(str(board))
    assert (via.top, via.net) == ("Top", "GND")


def test_saved_net_change(tmp_path):
    ref = tmp_path / "ref.kicad_pcb"
    cur = tmp_path / "cur.kicad_pcb"
    text = """(kicad_pcb (version 20261031)
        (layers (0 "F.Cu" signal "Top") (2 "B.Cu" signal "Bottom"))
        (gr_text "(via (net 123))")
        (via (at -1.000001 2) (drill 0.3) (layers "F.Cu" "B.Cu")
          (net "GND") (uuid "00c62925-76e5-4da4-9776-805e7e214afd")))"""
    ref.write_text(text)
    cur.write_text(text.replace('"GND"', '"123"'))
    result = audit_via_nets(str(cur), str(ref))
    assert result["vias_compared"] == 1
    assert result["net_transitions"] == {"GND -> 123": 1}
    change = result["net_changed"][0]
    assert change["position_mm"] == [-1.000001, 2.0]
    assert change["matched_by"] == "uuid"
    assert change["layers"] == "Top-Bottom"


def test_legacy_net_codes_are_local_to_each_snapshot(tmp_path):
    ref = tmp_path / "ref.kicad_pcb"
    cur = tmp_path / "cur.kicad_pcb"
    text = '(kicad_pcb (version 20240108) (net 1 "GND") (via (at 1 2) (layers "F.Cu" "B.Cu") (net 1) (tstamp a)))'
    ref.write_text(text)
    cur.write_text(text.replace("net 1", "net 7").replace("tstamp a", "uuid b"))
    assert audit_via_nets(str(cur), str(ref))["net_changed_count"] == 0
    cur.write_text(text.replace("(net 1)", "(net 0)").replace("tstamp a", "uuid b"))
    result = audit_via_nets(str(cur), str(ref))
    assert result["net_transitions"] == {"GND -> <no net>": 1}
    assert result["net_changed"][0]["matched_by"] == "position"


@pytest.mark.parametrize("bad", ["(kicad_sch)", "(kicad_pcb (via))", "(kicad_pcb (via (net 7)))"])
def test_bad_reference_is_not_a_clean_audit(tmp_path, bad):
    ref = tmp_path / "ref.kicad_pcb"
    ref.write_text(bad)
    result = audit_via_nets(str(ref), str(ref))
    assert not result["success"]
    assert ref.name in result["message"]
