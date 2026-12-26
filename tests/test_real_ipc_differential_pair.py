"""Set KICAD_PAIR_CLI to a nightly kicad-cli with api-server support."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

CLI = os.getenv("KICAD_PAIR_CLI")


@pytest.mark.integration
@pytest.mark.skipif(not CLI, reason="requires KiCad api-server")
def test_live_pair_without_pcbnew(tmp_path, monkeypatch):
    from kicad_api.ipc_backend import IPCBoardAPI
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.server import KiCadServer

    path = tmp_path / "pair.kicad_pcb"
    path.write_text("""(kicad_pcb (version 20240108) (generator pcbnew)
 (layers (0 "F.Cu" signal)(31 "B.Cu" signal)(36 "B.SilkS" user)(37 "F.SilkS" user)
 (38 "B.Mask" user)(39 "F.Mask" user)(44 "Edge.Cuts" user))
 (net 0 "") (net 1 "DP") (net 2 "DN"))""")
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

        params = dict(
            positiveNet="DP",
            negativeNet="DN",
            startPos=dict(x=10, y=10),
            endPos=dict(x=13, y=14),
            width=0.2,
            gap=0.15,
        )
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, runpy; sys.modules['pcbnew'] = None; runpy.run_module('kicad_interface', run_name='__main__')",
            ],
            cwd=Path(__file__).resolve().parents[1] / "python",
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=server.socket_url),
            input=json.dumps(dict(command="route_differential_pair", params=params)) + "\n",
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        result = json.loads(proc.stdout.splitlines()[-1])
        assert result["success"] and result["_backend"] == "ipc" and result["_realtime"], result
        assert result["diffPair"]["length"] == 5
        assert not result.get("warnings"), result
        tracks = board.get_tracks()
        assert len(tracks) == 2
        for track in tracks:
            sign = {"DP": 1, "DN": -1}[track.net.name]
            assert track.width == 200000
            assert (track.start.x, track.start.y) == (
                10000000 - sign * 140000,
                10000000 + sign * 105000,
            )
            assert (track.end.x, track.end.y) == (
                13000000 - sign * 140000,
                14000000 + sign * 105000,
            )

        api = IPCBoardAPI(client, lambda *args: None)
        live = api._get_board()
        with pytest.raises(ValueError, match="range"):
            api.add_differential_pair(
                "DP", "DN", dict(x=-100, y=0), dict(x=2200, y=0), "F.Cu", None, None
            )
        assert len(board.get_tracks()) == 2

        # Inject a partial write into a real commit and verify KiCad drops it.
        create = live.create_items
        monkeypatch.setattr(live, "create_items", lambda items: create(items[:1]))
        with pytest.raises(RuntimeError, match="both tracks"):
            api.add_differential_pair(
                "DP", "DN", dict(x=0, y=0), dict(x=1, y=0), "F.Cu", None, None
            )
        assert len(board.get_tracks()) == 2
    finally:
        server.stop()
