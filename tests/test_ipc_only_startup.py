"""Exercise the actual worker outside conftest's pcbnew stub, without KiCad."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

# Block pcbnew even if platform_helper discovers a local KiCad installation.
# A broken Windows install can find pcbnew.py but fail to load its native DLL.
_WORKER = """
import runpy
import sys
from unittest.mock import patch

class NoSwig:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "pcbnew":
            if sys.argv[1] == "_pcbnew":
                raise ImportError("DLL load failed while importing _pcbnew", name="_pcbnew")
            raise ModuleNotFoundError("No module named 'pcbnew'", name="pcbnew")

sys.meta_path.insert(0, NoSwig())
with patch("kicad_api.ipc_backend.IPCBackend") as backend:
    ipc = backend.return_value
    ipc.connect.return_value = ipc.is_connected.return_value = True
    ipc.get_version.return_value = "unknown"
    ipc.running_kicad_version.return_value = (11, 0, 0)
    ipc.get_board.return_value.get_size.return_value = {"width": 50, "height": 40}
    runpy.run_module("kicad_interface", run_name="__main__")
"""


@pytest.mark.parametrize(
    "mode, missing", [("ipc", "pcbnew"), ("ipc", "_pcbnew"), ("auto", "_pcbnew")]
)
def test_ipc_only_startup(mode, missing):
    commands = ["_warmup", "get_backend_info", "get_board_info", "create_project"]
    proc = subprocess.run(
        [sys.executable, "-c", _WORKER, missing],
        cwd=Path(__file__).resolve().parents[1] / "python",
        env=dict(os.environ, KICAD_BACKEND=mode),
        input="".join(json.dumps({"command": name, "params": {}}) + "\n" for name in commands),
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    ready, warmup, backend, board, refused = map(json.loads, proc.stdout.splitlines())
    assert ready == {"type": "ready"}
    assert warmup["success"] and warmup["_backend"] == "ipc"
    assert warmup["version"] == backend["version"] == "11.0.0"
    assert backend["success"] and backend["backend"] == "ipc" and backend["ipc_connected"]
    assert board["success"] and board["_backend"] == "ipc"
    assert board["boardInfo"]["size"]["width"] == 50
    assert not refused["success"]
    assert "create_project" in refused["message"] and "SWIG" in refused["message"]


def test_ipc_only_lists_edit_component():
    proc = subprocess.run(
        [sys.executable, "-c", _WORKER, "pcbnew"],
        cwd=Path(__file__).resolve().parents[1] / "python",
        env=dict(os.environ, KICAD_BACKEND="ipc"),
        input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n",
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    reply = json.loads(proc.stdout.splitlines()[-1])
    (tool,) = [t for t in reply["result"]["tools"] if t["name"] == "edit_component"]
    assert {"reference", "newReference", "value"} <= tool["inputSchema"]["properties"].keys()
