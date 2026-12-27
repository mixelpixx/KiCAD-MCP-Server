"""Live net class writes must never redirect to the project on disk."""

from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def live(tmp_path):
    from kicad_interface import KiCADInterface

    project_module = pytest.importorskip("kipy.project")
    if not hasattr(project_module.Project, "set_net_classes"):
        pytest.skip("Net class writes require kicad-python 0.9+")
    NetClass = project_module.NetClass
    board_file = tmp_path / "board.kicad_pcb"
    board_file.write_bytes(b"original")
    pro = board_file.with_suffix(".kicad_pro")
    pro.write_bytes(b"original project")
    iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.session_backend = "ipc"
    iface.session_board_path = str(board_file)
    iface._try_enable_ipc_backend = MagicMock()
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = str(board_file)
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.get_open_board_path.return_value = str(board_file)
    board = iface.ipc_board_api._get_board.return_value
    iface.ipc_board_api._kicad.get_board.return_value = board
    board.document = NS(
        project=NS(path=str(tmp_path), name="board"), board_filename=board_file.name
    )
    project = board.get_project.return_value
    default = NetClass(None)
    default.proto.name = "Default"
    default.priority = 2147483647
    default.track_width = 250000
    default.clearance = 150000
    power = NetClass(None)
    power.proto.name = "Power"
    power.track_width = 450000
    power.clearance = 300000
    power.priority = 4
    classes = {c.name: c for c in [default, power]}
    project.get_net_classes.side_effect = lambda: list(classes.values())
    project.set_net_classes.side_effect = lambda updates: classes.update(
        {c.name: c for c in updates}
    )
    saved = MagicMock(return_value={"success": True, "source": "file"})
    iface.command_routes = {"create_netclass": saved, "assign_net_to_class": saved}
    yield iface, board, project, classes, saved
    assert pro.read_bytes() == b"original project"
    assert board_file.read_bytes() == b"original"
    board.save.assert_not_called()


def test_create(live):
    iface, board, project, classes, saved = live
    result = iface.handle_command(
        "create_netclass",
        dict(
            name="Fast bus",
            traceWidth=0.412345,
            viaDiameter=0.8,
            viaDrill=0.4,
            diffPairWidth=0.2,
            diffPairGap=0.18,
        ),
    )
    assert result["success"] and result["_realtime"], result
    assert result["persisted"] is False and "save_project" in result["message"]
    assert result["netClass"]["trackWidth"] == 0.412345
    new = classes["Fast bus"]
    assert (
        new.track_width,
        new.clearance,
        new.via_diameter,
        new.via_drill,
        new.diff_pair_track_width,
        new.diff_pair_gap,
    ) == (412345, 150000, 800000, 400000, 200000, 180000)
    assert classes["Default"].track_width == 250000
    assert classes["Power"].priority == 4
    project.set_net_classes.assert_called_once_with([new])
    saved.assert_not_called()


def test_update(live):
    iface, _, project, classes, _ = live
    result = iface.handle_command("create_netclass", dict(name="Power", trackWidth=0.52))
    assert result["success"], result
    assert classes["Power"].track_width == 520000
    assert classes["Power"].clearance == 300000
    assert classes["Power"].priority == 4


@pytest.mark.parametrize(
    "extra",
    [
        dict(name=" "),
        dict(name="a,b"),
        dict(name="power"),
        dict(nets=["GND"]),
        dict(nets="VCC"),
        dict(uviaDrill=0.1),
        dict(uviaDiameter=0.2),
        dict(traceWidth=True),
        dict(clearance=-1),
        dict(traceWidth=float("nan")),
        dict(clearance=float("inf")),
        dict(traceWidth=1e308),
        dict(traceWidth=1e-10),
        dict(viaDiameter=0.2, viaDrill=0.4),
        dict(boardPath="other.kicad_pcb"),
        dict(pcbPath="other.kicad_pcb"),
    ],
)
def test_invalid_or_unsupported_does_not_mutate(live, extra):
    iface, _, project, _, saved = live
    result = iface.handle_command("create_netclass", {"name": "Fast", **extra})
    assert not result["success"], result
    project.set_net_classes.assert_not_called()
    saved.assert_not_called()


@pytest.mark.parametrize("mode", ["cached", "switched", "unreadable", "timeout", "ignored"])
def test_no_stale_success(live, mode):
    iface, board, project, _, saved = live
    if mode == "cached":
        board.document.board_filename = "other.kicad_pcb"
    elif mode == "switched":
        iface.ipc_board_api.get_open_board_path.side_effect = [
            iface.session_board_path,
            "other.kicad_pcb",
        ]
    elif mode == "unreadable":
        project.get_net_classes.side_effect = TimeoutError("offline")
    elif mode == "timeout":
        project.set_net_classes.side_effect = TimeoutError("busy")
    else:
        project.set_net_classes.side_effect = None
    result = iface.handle_command("create_netclass", dict(name="Fast", traceWidth=0.32))
    assert not result["success"], result
    if mode in ("cached", "switched", "unreadable"):
        project.set_net_classes.assert_not_called()
    else:
        project.set_net_classes.assert_called_once()
        assert "verify" in result["message"].lower()
    saved.assert_not_called()


@pytest.mark.parametrize("command", ["create_netclass", "assign_net_to_class"])
def test_mismatched_target_never_writes_project(live, command):
    iface, _, project, _, saved = live
    result = iface.handle_command(
        command, {"name": "New", "boardPath": "other.kicad_pcb", "net": "GND", "netClass": "Power"}
    )
    assert not result["success"]
    saved.assert_not_called()
    project.set_net_classes.assert_not_called()


def test_missing_api_never_edits_open_project(live):
    iface, _, project, _, saved = live
    iface.session_backend = None
    iface.ipc_board_api = None
    result = iface.handle_command("create_netclass", {"name": "New"})
    assert not result["success"]
    saved.assert_not_called()


def test_swig_session_keeps_file_route(live):
    iface, _, project, _, saved = live
    iface.session_backend = "swig"
    result = iface.handle_command("create_netclass", {"name": "New", "nets": ["GND"]})
    assert result["success"] and result["source"] == "file", result
    saved.assert_called_once()
    project.set_net_classes.assert_not_called()


def test_unpinned_membership_cannot_bypass_live_guard(live):
    iface, _, project, _, saved = live
    iface.session_backend = None
    result = iface.handle_command(
        "assign_net_to_class", {"net": "GND", "netClass": "Power", "boardPath": "other.kicad_pcb"}
    )
    assert not result["success"]
    saved.assert_not_called()
    project.set_net_classes.assert_not_called()


def test_assignment_is_file_only(live):
    iface, _, project, _, saved = live
    result = iface.handle_command("assign_net_to_class", {"net": "GND", "netClass": "Power"})
    assert not result["success"]
    saved.assert_not_called()
    project.set_net_classes.assert_not_called()
