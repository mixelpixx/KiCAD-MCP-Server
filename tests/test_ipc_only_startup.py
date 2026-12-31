"""Exercise the actual worker outside conftest's pcbnew stub, without KiCad."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_FIXTURE = Path(__file__).parent / "fixtures" / "canonical_schematic.kicad_sch"

# Block pcbnew even if platform_helper discovers a local KiCad installation.
# A broken Windows install can find pcbnew.py but fail to load its native DLL.
_WORKER = """
import json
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
    ipc.get_open_schematics.return_value = json.loads(sys.argv[2])
    ipc.get_board.return_value.get_size.return_value = {"width": 50, "height": 40}
    runpy.run_module("kicad_interface", run_name="__main__")
"""


def _run_worker(commands, mode="ipc", missing="pcbnew", open_schematics=()):
    """Send (command, params) pairs to an IPC-only worker; return its replies."""
    proc = subprocess.run(
        [sys.executable, "-c", _WORKER, missing, json.dumps(list(open_schematics))],
        cwd=Path(__file__).resolve().parents[1] / "python",
        env=dict(os.environ, KICAD_BACKEND=mode),
        input="".join(json.dumps({"command": c, "params": p}) + "\n" for c, p in commands),
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    ready, *replies = map(json.loads, proc.stdout.splitlines())
    assert ready == {"type": "ready"}
    return replies


@pytest.mark.parametrize(
    "mode, missing", [("ipc", "pcbnew"), ("ipc", "_pcbnew"), ("auto", "_pcbnew")]
)
def test_ipc_only_startup(mode, missing):
    commands = ["_warmup", "get_backend_info", "get_board_info", "create_project"]
    warmup, backend, board, refused = _run_worker([(c, {}) for c in commands], mode, missing)
    assert warmup["success"] and warmup["_backend"] == "ipc"
    assert warmup["version"] == backend["version"] == "11.0.0"
    assert backend["success"] and backend["backend"] == "ipc" and backend["ipc_connected"]
    assert board["success"] and board["_backend"] == "ipc"
    assert board["boardInfo"]["size"]["width"] == 50
    assert not refused["success"]
    assert "create_project" in refused["message"] and "SWIG" in refused["message"]


def test_schematic_tools_edit_the_file_without_pcbnew(tmp_path):
    sch = tmp_path / "board.kicad_sch"
    shutil.copy(_FIXTURE, sch)
    session = [
        ("edit_schematic_component", {"reference": "C9", "value": "22n"}),
        ("add_schematic_wire", {"waypoints": [[50.8, 50.8], [76.2, 50.8]]}),
        ("add_schematic_net_label", {"netName": "VIN", "position": [50.8, 50.8]}),
        ("list_schematic_components", {}),
        ("list_schematic_wires", {}),
        ("list_schematic_labels", {}),
        ("find_wires_crossing_symbols", {}),
    ]
    replies = _run_worker([(c, {"schematicPath": str(sch), **p}) for c, p in session])

    for (command, _), reply in zip(session, replies):
        assert reply["success"], (command, reply)
        assert reply["_backend"] == "file" and reply["_realtime"] is False
    components, wires, labels = replies[3:6]
    assert [(c["reference"], c["value"]) for c in components["components"]] == [("C9", "22n")]
    assert len(wires["wires"]) == 1
    assert [label["name"] for label in labels["labels"]] == ["VIN"]


def test_every_schematic_file_command_is_served_without_pcbnew():
    from kicad_interface import KiCADInterface

    commands = sorted(KiCADInterface.SCHEMATIC_FILE_COMMANDS)
    for command, reply in zip(commands, _run_worker([(c, {}) for c in commands])):
        message = str(reply.get("message", ""))
        assert "SWIG" not in message and "Unknown command" not in message, (command, reply)
        assert "pcbnew" not in json.dumps(reply), (command, reply)


def test_schematic_open_in_kicad_is_still_protected_without_pcbnew(tmp_path):
    sch = tmp_path / "board.kicad_sch"
    shutil.copy(_FIXTURE, sch)
    before = sch.read_bytes()
    edit = {"schematicPath": str(sch), "reference": "C9", "value": "22n"}

    (reply,) = _run_worker(
        [("edit_schematic_component", edit)],
        open_schematics=[{"name": sch.name, "path": str(sch)}],
    )

    assert not reply["success"] and "open in KiCad" in reply["message"]
    assert sch.read_bytes() == before


def test_ipc_only_lists_edit_component():
    proc = subprocess.run(
        [sys.executable, "-c", _WORKER, "pcbnew", "[]"],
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
