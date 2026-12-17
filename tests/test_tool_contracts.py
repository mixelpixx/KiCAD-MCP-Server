"""Board effects of public tool calls (#407).

Add a row to fixtures/tool_contracts.json with the Zod arguments (also the
bridge payload), optional standalone jsonrpc arguments and the changed fields
of the selected item. Extend snapshot() for new observables. Run alongside
tests-ts/tool-contracts.test.ts. Set KICAD_CONTRACT_CLI to a nightly kicad-cli
to repeat each case on a private api-server.
"""

import json
import os
import shutil
import time
from copy import deepcopy
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

try:
    import jsonschema
except ImportError:
    jsonschema = None

bt = pytest.importorskip("kipy.board_types")
from kipy.geometry import Angle, Vector2

import kicad_interface as worker
from kicad_api.ipc_backend import IPCBoardAPI

FIXTURES = Path(__file__).parent / "fixtures"
CONTRACTS = json.loads((FIXTURES / "tool_contracts.json").read_text())
CLI = os.environ.get("KICAD_CONTRACT_CLI")


class MemoryBoard:
    """Return detached kipy objects. Only a pushed update becomes observable."""

    def __init__(self):
        self.items = {}
        self.nets = []
        for name in ("GND", "SIG"):
            net = bt.Net()
            net.name = name
            self.nets.append(net)
        for ref, x, y, angle in [("R1", 5, 5, 0), ("R2", 10, 20, 90)]:
            fp = bt.FootprintInstance()
            fp.reference_field.text.value = ref
            fp.position = Vector2.from_xy(x * 1000000, y * 1000000)
            fp.orientation = Angle.from_degrees(angle)
            fp.proto.id.value = ref
            self.items[ref] = fp
        for uid in ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"):
            track = bt.Track()
            track.proto.id.value = uid
            track.width = 200000
            track.net = self.nets[0]
            self.items[uid] = track

    def get_footprints(self):
        return [deepcopy(i) for i in self.items.values() if isinstance(i, bt.FootprintInstance)]

    def get_tracks(self):
        return [deepcopy(i) for i in self.items.values() if isinstance(i, bt.Track)]

    def get_vias(self):
        return []

    def get_nets(self):
        return deepcopy(self.nets)

    def begin_commit(self):
        self.pending = {}
        return self.pending

    def update_items(self, items):
        self.pending.update({i.id.value: deepcopy(i) for i in items})

    def push_commit(self, commit, message):
        assert commit is self.pending
        self.items.update(commit)
        self.pending = None


@pytest.fixture(
    params=[
        pytest.param("memory", marks=pytest.mark.unit),
        pytest.param(
            "nightly",
            marks=[
                pytest.mark.integration,
                pytest.mark.skipif(not CLI, reason="set KICAD_CONTRACT_CLI for KiCad api-server"),
            ],
        ),
    ]
)
def board(request, tmp_path):
    if request.param == "memory":
        yield MemoryBoard()
        return

    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.server import KiCadServer

    path = tmp_path / "tool_contracts.kicad_pcb"
    shutil.copyfile(FIXTURES / path.name, path)
    server = KiCadServer(CLI, str(path))
    server.start()
    try:
        client = KiCad(socket_path=server.socket_url)
        deadline = time.monotonic() + 15
        while True:
            try:
                live = client.get_board()
                break
            except (ApiError, ConnectionError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        yield live
    finally:
        server.stop()


def snapshot(board):
    state = {
        fp.reference_field.text.value: dict(
            x_nm=fp.position.x, y_nm=fp.position.y, degrees=fp.orientation.degrees % 360
        )
        for fp in board.get_footprints()
    }
    for track in board.get_tracks():
        state[track.id.value] = dict(width_nm=track.width, net=track.net.name)
    return state


@pytest.fixture
def send(monkeypatch, board):
    # Keep main's descriptor redirection local to the simulated stdio channel.
    monkeypatch.setattr(worker, "os", Mock(wraps=os, dup=Mock(), dup2=Mock()))
    monkeypatch.setattr(worker, "sys", Mock())
    api = IPCBoardAPI(SimpleNamespace(get_board=lambda: board), lambda *args: None)
    backend = SimpleNamespace(get_board=lambda: api, is_connected=lambda: True)
    monkeypatch.setattr(worker, "KICAD_BACKEND", "ipc")
    monkeypatch.setattr(worker, "USE_IPC_BACKEND", True)
    monkeypatch.setattr(worker, "ipc_backend", backend)

    def request(message):
        replies = []
        monkeypatch.setattr(worker, "_write_response", lambda fd, reply: replies.append(reply))
        worker.sys.stdin = StringIO(json.dumps(message) + "\n")
        worker.main()
        ready, reply = replies
        assert ready == {"type": "ready"}
        return reply

    return request


def rpc(send, method, **params):
    reply = send({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert reply["id"] == 1 and "error" not in reply, reply
    return reply["result"]


@pytest.mark.parametrize("case", CONTRACTS, ids=lambda case: case["name"])
@pytest.mark.parametrize("protocol", ["bridge", "jsonrpc"])
def test_tool_effect(board, send, case, protocol):
    name = case["name"]
    args = case["arguments"]
    before = snapshot(board)
    expected = deepcopy(before)
    target = args.get("reference") or args["traceUuid"]
    for field, value in case["expected"].items():
        assert before[target][field] != value, f"{field} already has the requested value"
        expected[target][field] = value

    if protocol == "jsonrpc":
        args = case.get("jsonrpc", args)
        schemas = {t["name"]: t["inputSchema"] for t in rpc(send, "tools/list")["tools"]}
        schema = schemas[name]
        # Extra keys are valid JSON Schema by default, but an unadvertised
        # argument cannot establish a public contract. Keep these checks in
        # Python-only CI even when the optional full validator is absent.
        assert set(schema.get("required", [])) <= args.keys() <= schema["properties"].keys()
        if jsonschema is not None:
            jsonschema.validate(args, schema)
        else:
            # All standalone cases currently use only strings and numbers.
            types = {"string": (str,), "number": (int, float)}
            for key, value in args.items():
                assert type(value) in types[schema["properties"][key]["type"]]
        response = rpc(send, "tools/call", name=name, arguments=args)
        result = json.loads(response["content"][0]["text"])
    else:
        result = send({"command": name, "params": args})

    assert result["success"] and result["_backend"] == "ipc", result
    assert snapshot(board) == expected
