"""Set KICAD_STACKUP_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_STACKUP_CLI")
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
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal "TOP") (31 "B.Cu" signal) (44 "Edge.Cuts" user))
 (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))
 (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.12) (loss_tangent 0.023))
 (layer "B.Cu" (type "copper") (thickness 0.035))))
 (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts")))"""


def test_real_worker(tmp_path):
    from commands.stackup import read_live_stackup

    active = tmp_path / "active.kicad_pcb"
    target = tmp_path / "physical stack.kicad_pcb"
    active.write_bytes(BOARD)
    target.write_bytes(BOARD)

    def call(path, **params):
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
            input=json.dumps(
                dict(command="set_stackup_layer", params=dict(boardPath=str(path), **params))
            )
            + "\n",
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert proc.returncode == 0, proc.stderr[-500:]
        return json.loads(proc.stdout.splitlines()[-1])

    with opened(active) as (_, socket):
        assert not call(active, index=0, thicknessMm=0.07)["success"]
        result = call(target, layer="TOP", thicknessMm=0.07)
        assert (
            result["success"] and result["_backend"] == "file" and not result["_realtime"]
        ), result
        assert result["layer"]["name"] == "TOP"
        changed = call(
            target, index=1, material="Test Core", thicknessMm=1.45, epsilonR=4.2, lossTangent=0.015
        )
        assert changed["success"], changed
        assert active.read_bytes() == BOARD
    with opened(target) as (b, _):
        b.save()
        stack = read_live_stackup(b, {})
        assert stack["success"], stack
        assert stack["boardThicknessMm"] == pytest.approx(1.555)
        top, core, back = stack["layers"]
        assert top["name"] == "TOP" and top["thicknessMm"] == 0.07 and back["thicknessMm"] == 0.035
        assert (
            core["material"] == "Test Core"
            and core["epsilonR"] == 4.2
            and core["lossTangent"] == 0.015
        )
        assert len(b.get_shapes()) == 1
    copy = tmp_path / "native.kicad_pcb"
    copy.write_bytes(target.read_bytes())
    with opened(active) as (_, socket):
        assert call(copy, layer="B.Cu", thicknessMm=0.05)["success"]
    with opened(copy) as (b, _):
        assert read_live_stackup(b, {})["boardThicknessMm"] == pytest.approx(1.57)
