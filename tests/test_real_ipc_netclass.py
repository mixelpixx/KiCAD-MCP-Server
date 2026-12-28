"""Run with KICAD_NETCLASS_CLI pointing to a KiCad 11 kicad-cli."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from utils.kicad_project import new_project_settings

CLI = os.getenv("KICAD_NETCLASS_CLI")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(not CLI, reason="requires KiCad 11")]


def test_live_netclass_worker(tmp_path):
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.server import KiCadServer

    pcb = tmp_path / "power board.kicad_pcb"
    pcb.write_bytes(b"""(kicad_pcb (version 20240108) (generator pcbnew)
 (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
 (net 1 "PWR")
 (gr_rect (start 0 0) (end 50 50) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts")))""")
    pro = pcb.with_suffix(".kicad_pro")
    settings = new_project_settings(pcb.stem)
    nets = settings["net_settings"]
    nets["classes"].append(dict(nets["classes"][0], name="Power", track_width=0.8, clearance=0.35))
    nets["netclass_patterns"] = [{"netclass": "Power", "pattern": "PWR"}]
    pro.write_bytes(json.dumps(settings).encode())
    original = pcb.read_bytes(), pro.read_bytes()
    server = KiCadServer(CLI, str(pcb))
    server.start()

    def call(command, **params):
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=server.socket_url),
            input=json.dumps({"command": command, "params": params}) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]
        return json.loads(proc.stdout.splitlines()[-1])

    try:
        client = KiCad(socket_path=server.socket_url)
        deadline = time.monotonic() + 15
        while True:
            try:
                project = client.get_board().get_project()
                break
            except (ApiError, ConnectionError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        assert not call("create_netclass", name="Not created", nets=["PWR"])["success"]
        assert not call("assign_net_to_class", net="PWR", netClass="Default")["success"]
        assert not call("create_netclass", name="Not created", uviaDiameter=0.25)["success"]
        assert all(c.name != "Not created" for c in project.get_net_classes())
        result = call(
            "create_netclass",
            name="Fast bus",
            traceWidth=0.456789,
            clearance=0.2,
            viaDiameter=0.9,
            viaDrill=0.45,
            diffPairWidth=0.25,
            diffPairGap=0.18,
        )
        assert result["success"] and result["_realtime"] and not result["persisted"], result
        result = call("create_netclass", name="Power", trackWidth=0.82)
        assert result["success"], result
        assert (pcb.read_bytes(), pro.read_bytes()) == original
        assert call("save_project")["success"]
        saved = json.loads(pro.read_bytes())["net_settings"]
        classes = {c["name"]: c for c in saved["classes"]}
        assert classes["Power"]["track_width"] == 0.82 and classes["Power"]["clearance"] == 0.35
        assert saved["netclass_patterns"] == nets["netclass_patterns"]
        fast = classes["Fast bus"]
        for key, value in dict(
            track_width=0.456789,
            clearance=0.2,
            via_diameter=0.9,
            via_drill=0.45,
            diff_pair_width=0.25,
            diff_pair_gap=0.18,
        ).items():
            assert fast[key] == pytest.approx(value)
    finally:
        server.stop()
