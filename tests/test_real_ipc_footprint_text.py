"""Set KICAD_FIELD_CLI to a KiCad 11 CLI with api-server support."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_FIELD_CLI")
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
 (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (36 "B.SilkS" user) (37 "F.SilkS" user) (44 "Edge.Cuts" user) (48 "B.Fab" user) (49 "F.Fab" user))
 (footprint "test:Part" (layer "B.Cu") (at 30 20 90)
 (property "Reference" "R1" (at 1 2 90) (layer "B.SilkS") (effects (font (size 1 1)) (justify mirror)))
 (property "Value" "10k" (at 3 4 90) (layer "B.Fab"))
 (property "Vendor" "Test" (at 2 1 90) (layer "B.Fab"))
 (fp_text user "Legend" (at 1 3 90) (layer "B.SilkS") (effects (font(size 1 1))))
 (pad "1" smd rect (at 0 0 90) (size 1 1) (layers "B.Cu" "B.Paste" "B.Mask") (property pad_prop_heatsink))))"""


def test_footprint_text_roundtrip(tmp_path):
    from kipy.board_types import BoardLayer, BoardText, Field

    path = tmp_path / "rotated back.kicad_pcb"
    path.write_bytes(BOARD)

    def call(field, **params):
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
            input=json.dumps(
                {
                    "command": "move_footprint_text",
                    "params": dict(reference="R1", field=field, **params),
                }
            )
            + "\n",
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]
        return json.loads(proc.stdout.splitlines()[-1])

    def verify(board):
        (fp,) = board.get_footprints()
        assert (fp.position.x, fp.position.y, fp.orientation.degrees, fp.layer) == (
            30000000,
            20000000,
            90,
            BoardLayer.BL_B_Cu,
        )
        named = {f.name: f for f in fp.texts_and_fields if isinstance(f, Field)}
        assert not named["Reference"].visible and named["Reference"].text.attributes.mirrored
        assert named["Value"].layer == BoardLayer.BL_B_SilkS
        assert named["Vendor"].text.value == "Test" and not named["Vendor"].visible
        (legend,) = [
            f for f in fp.texts_and_fields if isinstance(f, BoardText) and f.value == "Legend"
        ]
        for item, x, y in [
            (named["Reference"].text, 31234567, 21000000),
            (named["Value"].text, 25400000, 12700000),
            (named["Vendor"].text, 33000000, 25000000),
            (legend, 35000000, 16000000),
        ]:
            assert (item.position.x, item.position.y, item.attributes.angle) == (x, y, 90)

    with opened(path) as (board, socket):
        assert not call("ref", rotation=33, x=1, y=2)["success"]
        for key, params in [
            ("ref", dict(x=31.234567, y=21, visible=False)),
            ("value", dict(x=1000, y=500, unit="mil", layer="B.SilkS")),
            ("Vendor", dict(x=33, y=25, visible=False)),
            ("Legend", dict(x=35, y=16)),
        ]:
            result = call(key, **params)
            assert result["success"] and result["committed"] and result["_realtime"], result
        verify(board)
        assert path.read_bytes() == BOARD
        board.save()
    assert "pad_prop_heatsink" in path.read_text()
    with opened(path) as (board, _):
        verify(board)
