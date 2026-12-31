"""Set KICAD_STITCH_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_STITCH_CLI")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(not CLI, reason="requires KiCad 11")]


@contextmanager
def opened(path):
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.server import KiCadServer

    server = KiCadServer(CLI, str(path))
    server.start()
    try:
        client = KiCad(socket_path=server.socket_url, timeout_ms=60000)
        deadline = time.monotonic() + 15
        while True:
            try:
                board = client.get_board()
                break
            except (ApiError, ConnectionError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        yield board, server.socket_url
    finally:
        server.stop()


BOARD = b"""(kicad_pcb (version 20240108) (generator pcbnew)
 (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
 (net 1 "GND") (net 2 "SIG")
 (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))
 (segment (start 0.8 0.4) (end 0.8 10) (width 0.3) (layer "B.Cu") (net 2))
 (footprint "test:Part" (layer "F.Cu") (at 5.8 5.8)
  (property "Reference" "R1" (at 0 0) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 2 "SIG"))
  (pad "2" smd rect (at 3 0) (size 1 1) (layers "F.Cu") (net 1 "GND"))))"""


def worker(socket, **params):
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py")],
        env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
        input=json.dumps({"command": "add_gnd_stitching_vias", "params": params}) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr[-1000:]
    return json.loads(proc.stdout.splitlines()[-1])


@pytest.mark.parametrize("verify", [False, True])
def test_foreign_polygon_and_copper_text(tmp_path, verify):
    path = tmp_path / "copper.kicad_pcb"
    copper = b"""(gr_poly (pts (xy 3 3) (xy 17 3) (xy 17 17) (xy 3 17))
      (stroke (width 0.1) (type solid)) (fill yes) (layer "B.Cu") (net 2))
      (gr_text "SIG" (at 10.8 18.8) (layer "F.Cu")
      (effects (font (size 1 1) (thickness 0.15))))"""
    original = BOARD[:-1] + copper + b")"
    path.write_bytes(original)
    with opened(path) as (b, socket):

        def polygon_net():
            return next(s.net.name for s in b.get_shapes() if s.layer == 34)

        assert polygon_net() == "SIG"
        result = worker(socket, spacing=2, verifyWithDrc=verify)
        assert result["success"] and result["committed"], result
        points = [(v.position.x / 1e6, v.position.y / 1e6) for v in b.get_vias()]
        assert points and not any(2.5 < x < 17.5 and 2.5 < y < 17.5 for x, y in points)
        assert (10.8, 18.8) not in points
        assert polygon_net() == "SIG" and path.read_bytes() == original


def test_footprint_copper_and_ground_smd_pad(tmp_path):
    path = tmp_path / "footprint.kicad_pcb"
    original = BOARD[:-2] + b"""(fp_rect (start 2 2) (end 7 7) (layer "F.Cu")
      (stroke (width 0.1) (type solid)) (fill yes))
      (fp_text user "GND" (at 9 9) (layer "B.Cu")
      (effects (font (size 1 1) (thickness 0.12))))))"""
    path.write_bytes(original)
    with opened(path) as (b, socket):
        result = worker(socket, spacing=1)
        assert result["success"] and result["committed"], result
        points = {(v.position.x / 1e6, v.position.y / 1e6) for v in b.get_vias()}
        assert points and not points.intersection({(10.8, 10.8), (14.8, 14.8), (8.8, 5.8)})
        assert path.read_bytes() == original


def test_large_batch_and_copper_text_box(tmp_path):
    path = tmp_path / "large batch.kicad_pcb"
    original = BOARD.replace(b"(end 20 20)", b"(end 200 200)")[:-1] + b"""(gr_text_box "SIG"
        (start 40 40) (end 50 50) (layer "B.Cu")
        (effects (font (size 1 1) (thickness 0.15)))))"""
    path.write_bytes(original)
    with opened(path) as (board, socket):
        assert any(item.value == "SIG" for item in board.get_text())
        result = worker(socket, spacing=2, maxVias=9900)
        assert result["success"] and result["committed"], result
        assert "refill_zones" in result["message"]
        vias = board.get_vias()
        assert len(vias) == result["summary"]["placed_count"] == 9900
        assert not any(
            40_000_000 < v.position.x < 50_000_000 and 40_000_000 < v.position.y < 50_000_000
            for v in vias
        )
        assert path.read_bytes() == original


def test_cancel_incomplete_batch(tmp_path, monkeypatch):
    from commands.ipc_stitching import _apply
    from kipy.board_types import Via
    from kipy.geometry import Vector2

    path = tmp_path / "rollback.kicad_pcb"
    path.write_bytes(BOARD)
    with opened(path) as (board, _):
        net = next(n for n in board.get_nets() if n.name == "GND")
        vias = []
        for x in (10, 15):
            v = Via()
            v.position = Vector2.from_xy(x * 1000000, 10000000)
            v.net = net
            v.diameter = 600000
            v.drill_diameter = 300000
            v.is_free = True
            vias.append(v)
        create = board.create_items
        with monkeypatch.context() as m:
            m.setattr(board, "create_items", lambda items: create(items[:1]))
            result = _apply(board, vias, lambda: None)
            assert not result["success"] and result["committed"] is False
        assert not board.get_vias()
        assert _apply(board, vias, lambda: None) is None
        assert len(board.get_vias()) == 2
        assert path.read_bytes() == BOARD


def test_stitch_and_reopen(tmp_path):
    path = tmp_path / "stitch board.kicad_pcb"
    path.write_bytes(BOARD)
    with opened(path) as (board, socket):
        preview = worker(socket, dryRun=True)
        assert preview["success"] and preview["_realtime"], preview
        assert not board.get_vias()
        assert preview["summary"]["placed_count"] == 13, preview
        assert preview["summary"]["skipped_by_collision"] == 3
        assert not worker(socket, viaDrill=0.1)["success"]
        assert not board.get_vias()
        result = worker(socket, maxVias=3, verifyWithDrc=True)
        assert result["success"] and result["committed"], result
        assert result["summary"]["drc_runs"] >= 1
        assert result["placed"] == preview["placed"][:3]
        again = worker(socket, dryRun=True)
        assert again["placed"] == preview["placed"][3:], again
        assert path.read_bytes() == BOARD
        board.save()
    with opened(path) as (board, _):
        vias = board.get_vias()
        assert len(vias) == 3
        assert all(
            v.net.name == "GND"
            and v.is_free
            and v.diameter == 600000
            and v.drill_diameter == 300000
            for v in vias
        )
        assert {(v.position.x, v.position.y) for v in vias} == {
            (round(p["x"] * 1e6), round(p["y"] * 1e6)) for p in result["placed"]
        }
