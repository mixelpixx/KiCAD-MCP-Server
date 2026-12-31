"""Stitching DRC runs on a private KiCad 11 board, never the live board."""

import json
import os
import subprocess
from pathlib import Path

import pytest

bt = pytest.importorskip("kipy.board_types")


def _via(x, diameter=600000):
    from kipy.geometry import Vector2

    via = bt.Via()
    via.position = Vector2.from_xy(x, 5000000)
    via.diameter = diameter
    via.drill_diameter = 300000
    net = bt.Net()
    net.name = 'G"N\\D'
    via.net = net
    via.is_free = True
    return via


@pytest.fixture
def board(tmp_path):
    path = tmp_path / "sample.kicad_pcb"
    path.write_text('(kicad_pcb (version 20261031) (generator "pcbnew"))\n')
    path.with_suffix(".kicad_pro").write_text("{}")
    path.with_suffix(".kicad_dru").write_text(
        '(version 1) (rule "minimum" (constraint via_diameter (min 0.8mm)))'
    )
    return path


@pytest.mark.skipif(not os.getenv("KICAD_STITCH_CLI"), reason="requires KiCad 11 CLI")
def test_real_custom_rule_and_escaped_net(board, monkeypatch):
    from commands import stitch_drc

    monkeypatch.setenv("KICAD_CLI", os.environ["KICAD_STITCH_CLI"])
    run = subprocess.run
    reports = []

    def capture(args, **kwargs):
        result = run(args, **kwargs)
        reports.append(json.loads(Path(args[args.index("-o") + 1]).read_bytes()))
        return result

    monkeypatch.setattr(subprocess, "run", capture)
    small, large = _via(4123456), _via(9000000, 900000)
    before = [v.proto.SerializeToString() for v in (small, large)]
    kept, rejected, runs = stitch_drc.verify(board, [small, large])
    assert kept == [large] and kept[0] is large
    assert rejected == [{"x": 4.123, "y": 5.0, "rule": "via_diameter"}]
    assert runs == len(reports) == 1
    error = next(v for v in reports[0]["violations"] if v["type"] == "via_diameter")
    assert small.net.name in error["items"][0]["description"]
    assert [v.proto.SerializeToString() for v in (small, large)] == before


@pytest.mark.skipif(not os.getenv("KICAD_STITCH_CLI"), reason="requires KiCad 11 CLI")
def test_real_capped_report_rechecks_survivors(board, monkeypatch):
    from commands import stitch_drc

    monkeypatch.setenv("KICAD_CLI", os.environ["KICAD_STITCH_CLI"])
    big = _via(-3000000, 900000)
    small = [_via(i * 2000000) for i in range(205)]
    kept, rejected, runs = stitch_drc.verify(board, [big, *small])
    assert kept == [big]
    assert len(rejected) == len(small)
    assert {v["rule"] for v in rejected} == {"via_diameter"}
    assert runs == 2


@pytest.mark.skipif(not os.getenv("KICAD_STITCH_CLI"), reason="requires KiCad 11 CLI")
def test_real_custom_assertion(board, monkeypatch):
    from commands import stitch_drc

    monkeypatch.setenv("KICAD_CLI", os.environ["KICAD_STITCH_CLI"])
    board.with_suffix(".kicad_dru").write_bytes(
        b"""(version 1) (rule "no vias" (condition "A.Type == 'Via'")
            (constraint assertion "A.Type != 'Via'"))"""
    )
    kept, rejected, _ = stitch_drc.verify(board, [_via(5000000)])
    assert not kept and rejected[0]["rule"] == "assertion_failure"


@pytest.fixture
def fake_cli(monkeypatch):
    from commands import stitch_drc

    monkeypatch.setattr(stitch_drc, "resolve_kicad_cli", lambda: "kicad-cli")
    return stitch_drc


@pytest.mark.parametrize(
    "data",
    [
        None,
        b"{",
        {},
        {"violations": {}},
        {"violations": [{"type": "clearance", "items": []}]},
        {"violations": [{"type": "clearance", "items": [{}]}]},
        {"violations": [{"type": "clearance", "items": [{"uuid": "other"}]}] * 499},
        "timeout",
        "failed",
    ],
)
def test_incomplete_check_never_returns_survivors(fake_cli, board, monkeypatch, data):
    def run(args, **kwargs):
        if data == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if data == "failed":
            raise subprocess.CalledProcessError(1, args, stderr=b"bad rules")
        if data is not None:
            report = Path(args[args.index("-o") + 1])
            report.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="verifyWithDrc"):
        fake_cli.verify(board, [_via(0)])


def test_complete_clearance_list_above_199(fake_cli, board, monkeypatch):
    def run(args, **kwargs):
        report = Path(args[args.index("-o") + 1])
        entry = {"type": "clearance", "items": [{"uuid": "other"}]}
        report.write_bytes(json.dumps({"violations": [entry] * 259}).encode())

    monkeypatch.setattr(subprocess, "run", run)
    via = _via(0)
    assert fake_cli.verify(board, [via]) == ([via], [], 1)


def test_missing_cli_fails_closed(board, monkeypatch, fake_cli):
    monkeypatch.setattr(fake_cli, "resolve_kicad_cli", lambda: None)
    assert fake_cli.verify(board, []) == ([], [], 0)
    with pytest.raises(RuntimeError, match="kicad-cli"):
        fake_cli.verify(board, [_via(0)])


def test_one_budget_and_fresh_report_across_runs(board, monkeypatch, fake_cli):
    import re
    from types import SimpleNamespace

    clock = SimpleNamespace(monotonic=lambda: now[0])
    now = [100.0]
    monkeypatch.setattr(fake_cli, "time", clock)
    timeouts = []

    def run(args, **kwargs):
        assert "--all-track-errors" in args and "--refill-zones" in args
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["check"]
        timeouts.append(kwargs["timeout"])
        report = Path(args[args.index("-o") + 1])
        assert not report.exists()
        ids = re.findall(r'\(uuid "([^"]+)"\)', board.read_text())
        assert len(ids) == 3 - len(timeouts)
        violation = {"type": "clearance", "items": [{"uuid": ids[0]}]}
        report.write_text(json.dumps({"violations": [violation] * 499}))
        now[0] += 160

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="300"):
        fake_cli.verify(board, [_via(0), _via(2000000)])
    assert timeouts == [300, 140]
