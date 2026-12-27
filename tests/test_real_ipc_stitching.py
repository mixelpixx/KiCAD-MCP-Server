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
        client = KiCad(socket_path=server.socket_url)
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
