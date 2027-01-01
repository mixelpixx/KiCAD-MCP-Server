"""Set KICAD_RULES_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_RULES_CLI")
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


def test_worker_rules(tmp_path):
    from utils.ipc_design_rules import live_design_rules
    from utils.kicad_project import new_project_settings

    def setup(stem):
        pcb = tmp_path / (stem + ".kicad_pcb")
        pcb.write_bytes(
            b'(kicad_pcb (version 20240108) (generator pcbnew) (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user)))'
        )
        pro = pcb.with_suffix(".kicad_pro")
        settings = new_project_settings(pro.name)
        default = settings["net_settings"]["classes"][0]
        default.update(microvia_diameter=0.365, microvia_drill=0.14)
        settings["net_settings"]["classes"].append(
            dict(default, name="Power", track_width=0.75, priority=0)
        )
        pro.write_bytes(json.dumps(settings).encode())
        return pcb, pro

    def call(command="set_design_rules", **params):
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
            input=json.dumps(dict(command=command, params=params)) + "\n",
            text=True,
            capture_output=True,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr[-500:]
        return json.loads(proc.stdout.splitlines()[-1])

    pcb, pro = setup("open board")
    target, project = setup("closed")
    original = pcb.read_bytes(), pro.read_bytes()
    sizes = dict(trackWidth=0.345678, viaDiameter=0.9, viaDrill=0.45)
    limits = dict(
        clearance=0.15,
        minTrackWidth=0.14,
        minViaDiameter=0.55,
        minViaDrill=0.28,
        minMicroViaDiameter=0.25,
        minMicroViaDrill=0.12,
        holeClearance=0.31,
        holeToHoleMin=0.32,
    )
    with opened(pcb) as (b, socket):
        before = live_design_rules(b)
        assert not call(**sizes, **limits)["success"]
        assert not call(boardPath=str(pcb), **limits)["success"]
        assert before == live_design_rules(b)
        result = call(**sizes)
        assert result["success"] and result["_realtime"] and not result["persisted"], result
        assert all(result["rules"][key] == value for key, value in sizes.items())
        assert result["rules"]["clearance"] == before["rules"]["clearance"]
        assert live_design_rules(b)["rules"]["trackWidth"] == sizes["trackWidth"]
        assert original == (pcb.read_bytes(), pro.read_bytes())
        assert call("save_project")["success"]
        classes = {c["name"]: c for c in json.loads(pro.read_bytes())["net_settings"]["classes"]}
        assert classes["Power"]["track_width"] == 0.75
        assert classes["Default"]["track_width"] == sizes["trackWidth"]
        assert (
            classes["Default"]["microvia_diameter"] == 0.365
            and classes["Default"]["microvia_drill"] == 0.14
        )
        result = call(boardPath=str(target), **sizes, **limits)
        assert (
            result["success"]
            and result["persisted"]
            and result["_backend"] == "file"
            and not result["_realtime"]
        ), result
    with opened(target) as (b, _):
        b.save()
        rules = live_design_rules(b)["rules"]
        limits["minThroughDrill"] = limits.pop("minViaDrill")
        assert all(rules[k] == v for k, v in {**sizes, **limits}.items()), rules
        classes = {
            c["name"]: c for c in json.loads(project.read_bytes())["net_settings"]["classes"]
        }
        assert classes["Default"]["clearance"] == 0.2 and classes["Power"]["track_width"] == 0.75
