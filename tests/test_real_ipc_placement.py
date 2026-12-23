"""Opt in with KICAD_PLACEMENT_CLI=/path/to/nightly/kicad-cli.

Run a private API server on a disposable board. Exercise the actual Python
worker in a separate interpreter, outside conftest's pcbnew stub.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CLI = os.environ.get("KICAD_PLACEMENT_CLI")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLI, reason="requires a KiCad nightly with api-server"),
]


def _call(socket, path, apply):
    params = {
        "boardPath": str(path),
        "refs": ["R1", "R2", "U1"],
        "rotation_steps": [90],
        "apply": apply,
    }
    result = subprocess.run(
        [sys.executable, str(HERE.parent / "python/kicad_interface.py")],
        env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
        input=json.dumps({"command": "suggest_placement", "params": params}) + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout.splitlines()[-1])


def _nets(board):
    return {
        net.name: {item.id.value for item in board.get_items_by_net(net)}
        for net in board.get_nets()
        if net.name
    }


def _footprints(board):
    return {fp.reference_field.text.value: fp for fp in board.get_footprints()}


def test_nightly_placement(tmp_path):
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.server import KiCadServer

    path = tmp_path / "placement.kicad_pcb"
    original = (HERE / "fixtures" / path.name).read_bytes()
    path.write_bytes(original)
    server = KiCadServer(CLI, str(path))
    server.start()
    try:
        client = KiCad(socket_path=server.socket_url)
        # The socket starts listening before the board is available.
        deadline = time.monotonic() + 15
        while True:
            try:
                board = client.get_board()
                break
            except (ApiError, ConnectionError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        print(client.get_version())
        before = _footprints(board)
        nets = _nets(board)
        assert {name: len(ids) for name, ids in nets.items()} == {"GND": 4, "SIG": 4}
        assert before["U1"].locked and not before["X1"].locked
        preview = _call(server.socket_url, path, False)
        assert preview["success"] and not preview["applied"], preview
        assert preview["_backend"] == "ipc" and "warnings" not in preview
        assert {r: f.proto for r, f in _footprints(board).items()} == {
            r: f.proto for r, f in before.items()
        }
        assert path.read_bytes() == original

        result = _call(server.socket_url, path, True)
        assert result["success"] and result["applied"], result
        assert result["proposals"] == preview["proposals"]
        assert set(result["proposals"]) == {"R1", "R2"}
        assert result["score"]["hpwl_before_mm"] == 149.5
        assert result["score"]["hpwl_after_mm"] < 149.5
        assert result["score"]["overlaps_after"] == 0
        after = _footprints(board)
        assert set(after) == set(before)
        assert _nets(board) == nets
        for ref in ("U1", "X1"):
            assert after[ref].proto == before[ref].proto
        for ref, (x, y, angle) in result["proposals"].items():
            fp = after[ref]
            assert (fp.position.x, fp.position.y) == (round(x * 1e6), round(y * 1e6))
            assert fp.orientation.degrees % 360 == angle == (180 if ref == "R1" else 0)
            assert fp.id == before[ref].id and fp.layer == before[ref].layer
            assert fp.value_field.text.value == "10k"
            assert fp.definition.models[0].filename == "test.step"
            assert any(f.name == "MPN" and f.text.value == "ABC" for f in fp.definition.texts)
            assert [(p.id, p.net.name) for p in fp.definition.pads] == [
                (p.id, p.net.name) for p in before[ref].definition.pads
            ]
            # The asymmetric pad and offset courtyard turn with the anchor.
            sign = -1 if ref == "R1" else 1
            pad = fp.definition.pads[0].position
            assert (pad.x / 1e6 - x, pad.y / 1e6 - y) == pytest.approx(
                (2 * sign, 0.5 * sign), abs=1e-6
            )
            box = fp.definition.shapes[0].bounding_box()
            assert (box.center().x / 1e6 - x, box.center().y / 1e6 - y) == pytest.approx(
                (sign, 0), abs=1e-6
            )
            assert (abs(box.size.x), abs(box.size.y)) == pytest.approx((4e6, 2e6), abs=2)
            assert 5 <= x + sign - 2 < x + sign + 2 <= 65 and 4 <= y - 1 < y + 1 <= 44
        assert path.read_bytes() == original
    finally:
        server.stop()
