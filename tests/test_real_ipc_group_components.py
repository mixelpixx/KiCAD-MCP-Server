"""Set KICAD_GROUP_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_GROUP_CLI")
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


def test_group_worker_roundtrip(tmp_path):
    path = tmp_path / "input filter.kicad_pcb"
    fps = "".join(
        f'(footprint "test:Part" (layer "F.Cu") (at {i*10} 10) '
        f'(property "Reference" "R{i}" (at 0 0) (layer "F.SilkS")))'
        for i in (1, 2, 3)
    )
    original = f"""(kicad_pcb (version 20240108) (generator pcbnew)
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
      {fps})""".encode()
    path.write_bytes(original)

    def call(refs):
        params = {"references": refs, "groupName": "Input filter"}
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
            input=json.dumps({"command": "group_components", "params": params}) + "\n",
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]
        return json.loads(proc.stdout.splitlines()[-1])

    with opened(path) as (board, socket):
        assert call(["R1", "U9"])["missing"] == ["U9"]
        assert not board.get_groups()
        result = call(["R1", "R2", "R1"])
        assert result["success"] and result["_realtime"], result
        assert result["references"] == ["R1", "R2"]
        refused = call(["R2", "R3"])
        assert not refused["success"] and "Input filter" in refused["message"]
        assert path.read_bytes() == original
        board.save()
    with opened(path) as (board, _):
        (group,) = board.get_groups()
        assert group.name == "Input filter" and group.id.value == result["uuid"]
        assert {item.reference_field.text.value for item in group.items} == {"R1", "R2"}


def test_live_partial_reply_drops_group(tmp_path, monkeypatch):
    from commands.ipc_group import group_live

    path = tmp_path / "rollback.kicad_pcb"
    path.write_bytes(b"""(kicad_pcb (version 20240108) (generator pcbnew)
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
      (footprint "test:Part" (layer "F.Cu") (at 10 10)
        (property "Reference" "R1" (at 0 0) (layer "F.SilkS"))))""")
    with opened(path) as (board, _):
        params = {"references": ["R1"], "groupName": "Probe"}
        create = board.create_items

        def partial(items):
            create(items)
            return []

        monkeypatch.setattr(board, "create_items", partial)
        result = group_live(board, params, lambda: None)
        assert not result["success"] and result["committed"] is False, result
        assert not board.get_groups()
        monkeypatch.setattr(board, "create_items", create)
        push = board.push_commit

        def lost(*args):
            push(*args)
            raise TimeoutError("lost EndCommit reply")

        monkeypatch.setattr(board, "push_commit", lost)
        retry = group_live(board, params, lambda: None)
        assert retry["success"] and retry["committed"], retry
        assert len(board.get_groups()) == 1
