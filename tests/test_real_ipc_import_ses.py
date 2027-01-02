"""Opt in with KICAD_PLACEMENT_CLI=/path/to/kicad-cli (KiCad 11 or a nightly with api-server).

Import fixtures/ses_import.ses into a disposable copy of fixtures/ses_import.kicad_pcb
through the real Python worker, then compare the live board with what KiCad 10's
ImportSpecctraSES made of the same session (fixtures/ses_import.kicad10.json).
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
CLI = os.environ.get("KICAD_PLACEMENT_CLI")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLI, reason="requires a KiCad with api-server"),
]
MM = 1_000_000


def _call(socket, params):
    result = subprocess.run(
        [sys.executable, str(HERE.parent / "python/kicad_interface.py")],
        env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=socket),
        input=json.dumps({"command": "import_ses", "params": params}) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(result.stdout.splitlines()[-1])


def _dump(board):
    from kipy.proto.board.board_types_pb2 import BoardLayer

    index = {BoardLayer.BL_F_Cu: 0, BoardLayer.BL_B_Cu: 1}
    tracks, vias = [], []
    for t in board.get_tracks():
        rec = {
            "start": [t.start.x, t.start.y],
            "end": [t.end.x, t.end.y],
            "layer": index[t.layer],
            "width": t.width,
            "net": t.net.name,
            "locked": t.locked,
        }
        if type(t).__name__ == "ArcTrack":
            rec["mid"] = [t.mid.x, t.mid.y]
        tracks.append(rec)
    for v in board.get_vias():
        vias.append(
            {
                "pos": [v.position.x, v.position.y],
                "diameter": v.diameter,
                "drill": v.drill_diameter,
                "layers": sorted(
                    [index[v.padstack.drill.start_layer], index[v.padstack.drill.end_layer]]
                ),
                "net": v.net.name,
                "locked": v.locked,
            }
        )
    key = json.dumps
    return {"tracks": sorted(tracks, key=key), "vias": sorted(vias, key=key)}


def test_ipc_import_matches_kicad10(tmp_path):
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.server import KiCadServer

    path = tmp_path / "ses_import.kicad_pcb"
    shutil.copy(FIXTURES / path.name, path)
    original = path.read_bytes()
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

        result = _call(
            server.socket_url,
            {"sesPath": str(FIXTURES / "ses_import.ses"), "boardPath": str(path)},
        )
        assert result["success"], result
        assert result["_backend"] == "ipc" and result["saved"] is False
        assert result["import"] == {
            "removed": 2,
            "lockedKept": 1,
            "tracksCreated": 4,
            "arcsCreated": 1,
            "viasCreated": 4,
            "expectedAfter": 10,
        }
        assert result["placementMoved"] == ["R1"]
        assert result["placementSideChangesNotApplied"] == ["R2"]
        assert result["unknownNetsLeftUnconnected"] == ["GHOST"]
        assert result["ignoredWireShapes"] == 1
        assert len(result["skipped"]) == 3
        # Moving R1 rewrote it over IPC (#569); only the moved part is named.
        (warning,) = result["warnings"]
        assert "rewrote these footprints" in warning and "R1." in warning

        expected = json.loads((FIXTURES / "ses_import.kicad10.json").read_text())
        live = _dump(board)
        assert live["tracks"] == expected["tracks"]
        assert live["vias"] == expected["vias"]

        fps = {fp.reference_field.text.value: fp for fp in board.get_footprints()}
        assert (fps["R1"].position.x, fps["R1"].position.y) == (12 * MM, 10 * MM)
        assert fps["R1"].orientation.degrees % 360 == 90
        assert (fps["R2"].position.x, fps["R2"].position.y) == (50 * MM, 35 * MM)
        assert path.read_bytes() == original  # nothing saved
    finally:
        server.stop()
