"""Set KICAD_LAYER_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_LAYER_CLI")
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
 (layers (0 "F.Cu" signal "TOP") (31 "B.Cu" signal) (37 "F.SilkS" user) (44 "Edge.Cuts" user))
 (net 1 "GND") (segment (start 2 2) (end 3 3) (layer "B.Cu") (width 0.3) (net 1))
 (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))
 (gr_text "test" (at 4 5) (layer "F.SilkS") (effects (font (size 1 1)))))"""
STACK = b"""(setup (stackup (layer "F.SilkS" (type "Top Silk Screen")) (layer "F.Cu" (type "copper") (thickness 0.035)) (layer "dielectric 1" (type "core") (thickness 1.53) (material "Custom") (epsilon_r 4.12) (loss_tangent 0.023)) (layer "B.Cu" (type "copper") (thickness 0.035))))"""


def call(socket, **params):
    req = dict(
        command="add_layer",
        params={"type": "signal", "position": "inner", "number": 3, "name": "In3.Cu", **params},
    )
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py")],
        env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
        input=json.dumps(req) + "\n",
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr[-500:]
    return json.loads(proc.stdout.splitlines()[-1])


def test_expand_and_reopen(tmp_path):
    from kipy.board_types import BoardLayer as L

    path = tmp_path / "layer test.kicad_pcb"
    path.write_bytes(BOARD)

    def verify(board):
        assert board.get_copper_layer_count() == 6
        assert set(board.get_enabled_layers()) == original | {
            L.BL_In1_Cu,
            L.BL_In2_Cu,
            L.BL_In3_Cu,
            L.BL_In4_Cu,
        }
        assert board.get_layer_name(L.BL_F_Cu) == "TOP"
        assert board.get_layer_name(L.BL_In3_Cu) == "In3.Cu"
        assert [x.value for x in board.get_text()] == ["test"]
        assert len(board.get_shapes()) == 1
        assert [x.layer for x in board.get_tracks()] == [L.BL_B_Cu]
        assert sum(L.BL_F_Cu <= x.layer <= L.BL_B_Cu for x in board.get_stackup().layers) == 6

    with opened(path) as (board, socket):
        original = set(board.get_enabled_layers())
        for extra in [dict(name="Power"), dict(type="power"), dict(number=31), dict(number=1.5)]:
            assert not call(socket, **extra)["success"]
            assert set(board.get_enabled_layers()) == original
        result = call(socket)
        assert result["success"] and result["_realtime"] and result["changed"], result
        assert result["layer"]["id"] == 8 and result["copperLayerCount"] == 6
        assert "note" in result
        for extra in [
            dict(number=1, name="In1.Cu"),
            dict(position="top", name="TOP"),
            dict(position="bottom", name="B.Cu"),
        ]:
            reply = call(socket, **extra)
            assert reply["success"] and not reply["changed"], reply
        verify(board)
        assert path.read_bytes() == BOARD
        board.save()
    with opened(path) as (board, _):
        verify(board)


def test_physical_stackup_unchanged(tmp_path):
    path = tmp_path / "custom.kicad_pcb"
    original = BOARD.replace(b'(net 1 "GND")', STACK + b'(net 1 "GND")')
    path.write_bytes(original)
    with opened(path) as (board, socket):
        result = call(socket)
        assert not result["success"] and "stackup" in str(result).lower(), result
        assert board.get_copper_layer_count() == 2
        assert path.read_bytes() == original
