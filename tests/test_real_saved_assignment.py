"""Set KICAD_ASSIGN_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_ASSIGN_CLI")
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
 (net 1 "/HV+") (net 2 "/HV")
 (segment (start 1 1) (end 2 2) (width 0.3) (layer "F.Cu") (net 1))
 (segment (start 4 1) (end 5 2) (width 0.3) (layer "F.Cu") (net 2)))"""


def test_assignment_and_reassignment(tmp_path):
    from utils.kicad_project import new_project_settings

    def call(path, cls, net="HV+"):
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
            input=json.dumps(
                dict(
                    command="assign_net_to_class",
                    params=dict(boardPath=str(path), net=net, netClass=cls),
                )
            )
            + "\n",
            text=True,
            capture_output=True,
            timeout=45,
        )
        assert proc.returncode == 0, proc.stderr[-500:]
        return json.loads(proc.stdout.splitlines()[-1])

    settings = new_project_settings("saved.kicad_pro")
    classes = settings["net_settings"]["classes"]
    classes.extend(
        [
            dict(classes[0], name="Power", priority=0, track_width=0.8),
            dict(classes[0], name="Bus", priority=1, track_width=0.45),
        ]
    )
    path = tmp_path / "saved.kicad_pcb"
    collision = tmp_path / "collision.kicad_pcb"
    collision.write_bytes(BOARD.replace(b'"/HV+"', b'"/P$"').replace(b'"/HV"', b'"/P[$]"'))
    project = collision.with_suffix(".kicad_pro")
    original = json.dumps(settings).encode()
    project.write_bytes(original)
    active = tmp_path / "probe.kicad_pcb"
    active.write_bytes(BOARD)
    with opened(active) as (_, socket):
        refused = call(collision, "Power", "P$")
        assert not refused["success"] and "/P[$]" in refused["errorDetails"], refused
        assert project.read_bytes() == original
    with opened(collision) as (board, _):
        effective = board.get_netclass_for_nets(board.get_nets())
        assert effective["/P$"].name == effective["/P[$]"].name == "Default"
    # Control: a pattern alone, without any derived assignments, affects both nets.
    control = tmp_path / "control.kicad_pcb"
    control.write_bytes(collision.read_bytes())
    unsafe = json.loads(original)
    unsafe["net_settings"]["netclass_assignments"] = None
    unsafe["net_settings"]["netclass_patterns"] = [{"netclass": "Power", "pattern": "/P[$]"}]
    control.with_suffix(".kicad_pro").write_bytes(json.dumps(unsafe).encode())
    with opened(control) as (board, _):
        effective = board.get_netclass_for_nets(board.get_nets())
        assert effective["/P$"].name == effective["/P[$]"].name == "Power"
    for cls in ("Power", "Bus", "Default"):
        folder = tmp_path / cls
        folder.mkdir()
        active = folder / "active.kicad_pcb"
        active.write_bytes(BOARD)
        path = folder / path.name
        pro = path.with_suffix(".kicad_pro")
        path.write_bytes(BOARD if cls == "Power" else native)
        pro.write_bytes(json.dumps(settings).encode())
        original = path.read_bytes()
        with opened(active) as (_, socket):
            assert not call(active, cls)["success"]
            result = call(path, cls)
            assert (
                result["success"]
                and result["persisted"]
                and result["_backend"] == "file"
                and not result["_realtime"]
            ), result
            assert result["net"] == "/HV+" and result["netClass"] == cls
            assert path.read_bytes() == original and active.read_bytes() == BOARD
        with opened(path) as (board, _):
            effective = board.get_netclass_for_nets(board.get_nets())
            assert effective["/HV+"].name == cls and effective["/HV"].name == "Default", effective
            board.save()
        native = path.read_bytes()
        settings = json.loads(pro.read_bytes())
        assert settings["net_settings"]["netclass_patterns"] == [
            {"netclass": cls, "pattern": r"/HV\+"}
        ]
        # Simulate the schematic sync discarding derived assignments.
        settings["net_settings"]["netclass_assignments"] = None
        copy = folder / "pattern.kicad_pcb"
        copy.write_bytes(native)
        copy.with_suffix(".kicad_pro").write_bytes(json.dumps(settings).encode())
        with opened(copy) as (board, _):
            effective = board.get_netclass_for_nets(board.get_nets())
            assert effective["/HV+"].name == cls and effective["/HV"].name == "Default", effective
