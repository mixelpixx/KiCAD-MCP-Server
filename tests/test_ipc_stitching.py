"""Exercise the stitching dispatcher with real Via messages and a fake editor."""

import json
import sys
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit
CMD = "add_gnd_stitching_vias"


@pytest.fixture
def live(monkeypatch, tmp_path):
    from kicad_interface import KiCADInterface

    st = NS()
    for module in ("stitch_geometry", "stitch_outline", "stitch_drc"):
        monkeypatch.setitem(sys.modules, "commands." + module, st)
    types = pytest.importorskip("kipy.board_types")
    if not hasattr(types.Via, "is_free"):
        pytest.skip("needs free vias")
    iface = KiCADInterface.__new__(KiCADInterface)
    path = tmp_path / "test.kicad_pcb"
    path.write_bytes(b"saved")
    iface.board = None
    iface.use_ipc = True
    iface.session_backend = "ipc"
    iface.session_board_path = str(path)
    iface._try_enable_ipc_backend = MagicMock()
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = str(path)
    iface.ipc_board_api = MagicMock()
    monkeypatch.setattr("kipy.KiCad", MagicMock(return_value=iface.ipc_board_api._kicad))
    board = iface.ipc_board_api._kicad.get_board.return_value
    board.document = NS(project=NS(path=str(tmp_path), name="test"), board_filename=path.name)
    iface.command_routes = {CMD: MagicMock(return_value={"success": True})}
    net = types.Net()
    net.name = "VSS"
    board.get_nets.return_value = [net]
    board.get_footprints.return_value = [
        NS(reference_field=NS(text=NS(value="U1")), position=NS(x=4000000, y=5000000))
    ]
    board.get_vias.return_value = []
    board.content = b"live"
    board.rules = dict(
        min_through_hole_diameter=0.25,
        min_via_diameter=0.5,
        min_via_annular_width=0.1,
        min_hole_to_hole=0.25,
        min_hole_clearance=0.5,
        min_clearance=0.15,
        min_copper_edge_clearance=0.5,
    )

    @contextmanager
    def snapshot(b):
        assert b is board
        copy = tmp_path / "private.kicad_pcb"
        copy.write_bytes(board.content)
        copy.with_suffix(".kicad_pro").write_bytes(
            json.dumps({"board": {"design_settings": {"rules": board.rules}}}).encode()
        )
        yield copy

    monkeypatch.setattr("commands.ipc_stitching.board_snapshot", snapshot)
    st.outline = lambda *args: ((0, 0, 20000000, 20000000), lambda x, y: True)
    st.obstacles = lambda *args: lambda x, y: False
    st.filled = lambda *args: lambda x, y: x < 5000000

    def create(items):
        board.pending = deepcopy(items)
        for i, v in enumerate(board.pending):
            v.id.value = f"new{i}"
        return board.pending

    board.create_items.side_effect = create
    board.push_commit.side_effect = lambda *args: board.get_vias.return_value.extend(board.pending)
    yield iface, board
    iface.command_routes[CMD].assert_not_called()
    board.save.assert_not_called()
    assert path.read_bytes() == b"saved"


def call(live, **params):
    return live[0].handle_command(CMD, params)


def test_preview_and_write(live):
    _, board = live
    preview = call(live, dryRun=True, strategies=["in_zones"])
    assert preview["success"] and preview["_realtime"], preview
    assert len(preview["placed"]) == 4 and preview["summary"]["skipped_by_zone_membership"] == 12
    board.begin_commit.assert_not_called()
    result = call(
        live, strategies=["around_refs", "grid"], densifyRefs=["U1"], densifyRadius=0, maxVias=2
    )
    assert result["success"] and result["committed"], result
    assert "refill_zones" in result["message"]
    assert result["placed"] == [dict(x=4, y=5, unit="mm"), dict(x=0.8, y=0.8, unit="mm")]
    assert all(v.net.name == "VSS" and v.is_free for v in board.pending)
    board.push_commit.assert_called_once()
    board.drop_commit.assert_not_called()


@pytest.mark.parametrize(
    "params",
    [
        dict(viaSize=0.4),
        dict(viaDrill=0.2),
        dict(viaDrill=0.45),
        dict(viaDrill=0.6),
        dict(spacing=0),
        dict(spacing=1e-9),
        dict(spacing=0.0001),
        dict(viaSize=float("nan")),
        dict(clearance=-1),
        dict(edgeMargin=float("inf")),
        dict(maxVias=-1),
        dict(maxVias=True),
        dict(dryRun="false"),
        dict(verifyWithDrc=1),
        dict(densifyRadius=1.5),
        dict(strategies=["bad"]),
        dict(gndNet="GND"),
        dict(boardPath="other"),
        dict(pcbPath="other"),
    ],
)
def test_invalid(live, params):
    assert not call(live, **params)["success"]
    live[1].begin_commit.assert_not_called()


@pytest.mark.parametrize("mode", ["board", "project", "document", "offline", "api", "drc"])
def test_stale(live, mode, monkeypatch):
    st = sys.modules["commands.stitch_drc"]
    iface, b = live
    if mode == "document":
        b.document.board_filename = "other.kicad_pcb"
    if mode == "offline":
        b.get_nets.side_effect = TimeoutError()
    if mode == "api":
        iface.session_backend = None
        iface.ipc_board_api = None

    def verify(path, vias):
        if mode == "board":
            b.content = b"changed"
        if mode == "project":
            b.rules["min_clearance"] = 1
        if mode == "drc":
            raise TimeoutError()
        return vias, [], 1

    st.verify = verify
    assert not call(live, verifyWithDrc=True)["success"]
    b.begin_commit.assert_not_called()


@pytest.mark.parametrize(
    "mode", ["partial", "duplicate", "attached", "push", "drop", "read", "missing"]
)
def test_transaction(live, mode):
    _, b = live
    create = b.create_items.side_effect

    def bad(items):
        vias = create(items)
        if mode == "partial":
            return vias[:1]
        if mode == "duplicate":
            vias[1].id.value = vias[0].id.value
        if mode == "attached":
            vias[0].is_free = False
        return vias

    b.create_items.side_effect = bad
    if mode in ("push", "drop"):
        b.push_commit.side_effect = TimeoutError()
    if mode == "drop":
        b.drop_commit.side_effect = TimeoutError()
    if mode == "read":
        b.push_commit.side_effect = lambda *a: setattr(b.get_vias, "side_effect", TimeoutError())
    if mode == "missing":
        b.push_commit.side_effect = None
    result = call(live, maxVias=3)
    assert not result["success"], result
    if mode in ("read", "missing"):
        assert result["committed"] is True
        b.drop_commit.assert_not_called()
    else:
        b.drop_commit.assert_called_once_with(b.begin_commit.return_value)
        assert result["committed"] is (None if mode == "drop" else False)


def test_lost_push_reply_checks_new_ids_and_geometry(live):
    import kipy

    _, board = live

    def lost(*args):
        board.get_vias.return_value.extend(board.pending)
        raise TimeoutError()

    board.push_commit.side_effect = lost
    board.drop_commit.side_effect = TimeoutError()
    result = call(live, maxVias=3)
    assert result["success"] and result["committed"]
    assert kipy.KiCad.call_args.kwargs["timeout_ms"] == 60000
    board.create_items.assert_called_once()
    board.drop_commit.assert_not_called()
