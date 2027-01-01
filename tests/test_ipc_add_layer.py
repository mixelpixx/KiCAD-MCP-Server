"""Guard the non-undoable SetBoardEnabledLayers call."""

from contextlib import contextmanager
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def live(tmp_path, monkeypatch):
    from commands.board import ipc_layers
    from kicad_interface import KiCADInterface

    L = pytest.importorskip("kipy.board_types").BoardLayer
    iface = KiCADInterface.__new__(KiCADInterface)
    path = tmp_path / "a.kicad_pcb"
    path.write_bytes(b"original")
    iface.board = None
    iface.use_ipc = True
    iface.session_backend = "ipc"
    iface.session_board_path = str(path)
    iface._try_enable_ipc_backend = MagicMock()
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = str(path)
    iface.ipc_board_api = MagicMock()
    b = iface.ipc_board_api._kicad.get_board.return_value
    b.document = NS(project=NS(path=str(tmp_path)), board_filename=path.name)
    b.layers = [L.BL_F_Cu, L.BL_B_Cu, L.BL_Edge_Cuts, L.BL_User_1]
    b.get_enabled_layers.side_effect = lambda: list(b.layers)
    b.get_copper_layer_count.side_effect = lambda: len(b.layers) - 2
    b.get_layer_name.side_effect = lambda n: L.Name(n)[3:].replace("_", ".")
    b.get_stackup.side_effect = lambda: NS(layers=[NS(layer=x) for x in b.layers if x <= L.BL_B_Cu])

    def apply(count, other):
        assert set(other) == {L.BL_Edge_Cuts, L.BL_User_1}
        b.layers = [L.BL_F_Cu, *range(L.BL_In1_Cu, L.BL_In1_Cu + count - 2), L.BL_B_Cu, *other]
        return list(b.layers)

    b.set_enabled_layers.side_effect = apply
    copy = tmp_path / "copy.kicad_pcb"
    copy.write_bytes(
        b'(kicad_pcb (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user) (39 "User.1" user)) (setup))'
    )

    @contextmanager
    def snapshot(board, include_project=False):
        assert board is b
        yield copy

    monkeypatch.setattr(ipc_layers, "board_snapshot", snapshot)
    iface.command_routes = {"add_layer": MagicMock(return_value={"success": True})}
    yield iface, b, copy
    iface.command_routes["add_layer"].assert_not_called()
    assert path.read_bytes() == b"original"
    b.save.assert_not_called()


def test_new_name_collides_with_a_custom_layer(live):
    _, b, copy = live
    copy.write_bytes(copy.read_bytes().replace(b'"F.Cu" signal', b'"F.Cu" signal "In2.Cu"'))
    assert not call(live)["success"]
    b.set_enabled_layers.assert_not_called()


def call(live, **params):
    return live[0].handle_command(
        "add_layer",
        {"position": "inner", "number": 1, "name": "In1.Cu", "type": "copper", **params},
    )


@pytest.mark.parametrize("n,count,native", [(1, 4, 4), (2, 4, 6), (3, 6, 8), (30, 32, 62)])
def test_ordinal(live, n, count, native):
    result = call(live, number=n, name=f"In{n}.Cu")
    assert result["success"] and result["_realtime"] and result["changed"], result
    assert result["copperLayerCount"] == count and result["layer"]["id"] == native
    assert ("note" in result) == bool(n % 2)
    live[1].set_enabled_layers.assert_called_once()


@pytest.mark.parametrize(
    "extra",
    [dict(number=n) for n in (False, True, 0, 31, None, 1.5, "1.2")]
    + [dict(type=t) for t in ("technical", "user", "power", "mixed", "jumper")]
    + [
        dict(name="VCC"),
        dict(name="In2.Cu"),
        dict(position="side"),
        dict(boardPath="wrong"),
        dict(pcbPath="wrong"),
    ],
)
def test_bad_request(live, extra):
    assert not call(live, **extra)["success"]
    live[1].set_enabled_layers.assert_not_called()


@pytest.mark.parametrize(
    "mode",
    [
        "wrong",
        "switch",
        "offline",
        "stale",
        "unknown",
        "missing",
        "stackup",
        "count",
        "power",
        "changed",
    ],
)
def test_unsafe(live, mode):
    iface, b, copy = live
    if mode == "wrong":
        b.document.board_filename = "other.kicad_pcb"
    if mode == "switch":
        iface.ipc_backend.get_open_board_path.side_effect = [iface.session_board_path, "other"]
    if mode == "offline":
        iface.ipc_board_api = None
    if mode == "stale":
        b.get_enabled_layers.side_effect = TimeoutError()
    if mode == "unknown":
        b.layers[-1] = 0
    if mode == "missing":
        b.layers.pop()
    if mode == "count":
        b.get_copper_layer_count.side_effect = lambda: 4
    if mode == "stackup":
        copy.write_bytes(copy.read_bytes().replace(b"(setup)", b'(setup (stackup (layer "F.Cu")))'))
    if mode == "power":
        copy.write_bytes(copy.read_bytes().replace(b"signal", b"power"))
    if mode == "changed":
        b.get_enabled_layers.side_effect = [list(b.layers), b.layers + [54]]
    extra = {"name": "F.Cu", "position": "top"} if mode == "power" else {}
    result = call(live, **extra)
    assert not result["success"], result
    b.set_enabled_layers.assert_not_called()


@pytest.mark.parametrize("mode", ["lost", "ignored", "missing", "busy", "stack"])
def test_verify_irreversible_update(live, mode):
    _, b, _ = live
    apply = b.set_enabled_layers.side_effect

    def change(count, layers):
        if mode == "ignored":
            return b.layers
        reply = apply(count, layers)
        if mode == "missing":
            b.layers.pop()
        if mode == "stack":
            b.get_stackup.side_effect = lambda: NS(layers=[])
        if mode == "busy":
            b.get_enabled_layers.side_effect = TimeoutError()
        if mode in ("lost", "busy"):
            raise TimeoutError()
        return reply

    b.set_enabled_layers.side_effect = change
    result = call(live)
    assert result["success"] == (mode == "lost"), result
    if mode == "busy":
        assert result["changed"] is None
    b.set_enabled_layers.assert_called_once()
