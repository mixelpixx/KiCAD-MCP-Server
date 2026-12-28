"""Set KICAD_COLOR_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_COLOR_CLI")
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


def test_worker_edits_only_closed_project(tmp_path):
    from utils.kicad_project import new_project_settings

    def project(name):
        pcb = tmp_path / (name + ".kicad_pcb")
        pcb.write_bytes(b"""(kicad_pcb (version 20240108) (generator pcbnew)
         (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
         (net 1 "GND") (segment (start 1 1) (end 2 2) (width 0.3) (layer "F.Cu") (net 1)))""")
        pro = pcb.with_suffix(".kicad_pro")
        pro.write_bytes(json.dumps(new_project_settings(name)).encode())
        return pcb, pro

    def call(socket, pcb, **params):
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
            input=json.dumps(
                dict(command="set_net_color", params=dict(boardPath=str(pcb), net="GND", **params))
            )
            + "\n",
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr[-500:]
        return json.loads(proc.stdout.splitlines()[-1])

    active, other = project("active")
    pcb, pro = project("closed board")
    with opened(active) as (_, socket):
        original = other.read_bytes(), pcb.read_bytes()
        refused = call(socket, active, color="#FFFFFF")
        assert not refused["success"] and refused.get("boardOpenInKicad"), refused
        result = call(socket, pcb, color="#FF7D00")
        assert (
            result["success"] and result["_backend"] == "file" and not result["_realtime"]
        ), result
        assert original == (other.read_bytes(), pcb.read_bytes())
    with opened(pcb) as (board, _):
        board.save()
        assert json.loads(pro.read_bytes())["net_settings"]["net_colors"] == {
            "GND": "rgb(255, 125, 0)"
        }
    assert b'(net "GND")' in pcb.read_bytes()
    # Some api-server builds leave a project lock after stop(). Exercise the
    # saved native board in a fresh directory without removing any editor lock.
    copy = tmp_path / "reloaded"
    copy.mkdir()
    (copy / pcb.name).write_bytes(pcb.read_bytes())
    (copy / pro.name).write_bytes(pro.read_bytes())
    pcb, pro = copy / pcb.name, copy / pro.name
    with opened(active) as (_, socket):
        cleared = call(socket, pcb, clear=True)
        assert cleared["success"] and cleared["color"] is None, cleared
    with opened(pcb) as (board, _):
        board.save()
        assert not json.loads(pro.read_bytes())["net_settings"]["net_colors"]
