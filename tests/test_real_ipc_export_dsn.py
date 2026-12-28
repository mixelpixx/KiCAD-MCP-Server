"""Run with KICAD_DSN_CLI pointing to KiCad 11's kicad-cli."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_DSN_CLI")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(not CLI, reason="requires KiCad 11")]


def test_live_specctra_worker(tmp_path):
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.geometry import Vector2
    from kipy.server import KiCadServer
    from utils.kicad_project import new_project_settings

    pcb = tmp_path / "power board.kicad_pcb"
    pcb.write_bytes(
        b"""(kicad_pcb (version 20240108) (generator pcbnew)
 (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
 (net 1 "PWR")
 (gr_rect (start 0 0) (end 50 50) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))
 (footprint "test:One" (layer "F.Cu") (at 10 10)
   (property "Reference" "R1" (at 0 0) (layer "F.SilkS"))
   (pad "1" thru_hole circle (at 0 0) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask") (net 1 "PWR")))
 (footprint "test:One" (layer "F.Cu") (at 25 25)
   (property "Reference" "R2" (at 0 0) (layer "F.SilkS"))
   (pad "1" thru_hole circle (at 0 0) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask") (net 1 "PWR"))))"""
    )
    pro = pcb.with_suffix(".kicad_pro")
    settings = new_project_settings(pcb.stem)
    nets = settings["net_settings"]
    nets["classes"].append(dict(nets["classes"][0], name="Power", track_width=2.0, clearance=0.35))
    nets["netclass_patterns"] = [{"netclass": "Power", "pattern": "PWR"}]
    pro.write_bytes(json.dumps(settings).encode())
    original = pcb.read_bytes(), pro.read_bytes()
    server = KiCadServer(CLI, str(pcb))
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
        fp = next(f for f in board.get_footprints() if f.reference_field.text.value == "R1")
        fp.position = Vector2.from_xy(17500000, 12500000)
        board.update_items([fp])
        project = board.get_project()
        classes = project.get_net_classes()
        next(c for c in classes if c.name == "Power").track_width = 2300000
        project.set_net_classes(classes)
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(
                os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=server.socket_url, KICAD_CLI=CLI
            ),
            input=json.dumps({"command": "export_dsn", "params": {"boardPath": str(pcb)}}) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]
        result = json.loads(proc.stdout.splitlines()[-1])
        assert result["success"] and result["_realtime"], result
        assert result["netClasses"]["applied"] == ["Power"]
        text = pcb.with_suffix(".dsn").read_text()
        assert "(place R1 17500 -12500" in text
        assert "(class Power PWR" in text and "(width 2300)" in text and "(clearance 350)" in text
        assert (pcb.read_bytes(), pro.read_bytes()) == original
    finally:
        server.stop()
