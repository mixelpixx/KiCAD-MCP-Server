"""Live placement clearance and file fallback."""

from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


@pytest.fixture
def iface():
    from kicad_interface import KiCADInterface

    obj = KiCADInterface.__new__(KiCADInterface)
    obj.ipc_backend = MagicMock()
    obj.ipc_backend.get_open_board_path.return_value = "/board.kicad_pcb"
    obj.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    board = MagicMock()
    board.document = NS(project=NS(path="/"), board_filename="board.kicad_pcb")
    obj.ipc_board_api._board = board
    obj.use_ipc = True
    obj.board = None
    obj._try_enable_ipc_backend = lambda force=False: False
    obj.command_routes = {
        "check_placement_clearance": lambda params: dict(success=True, source="file")
    }
    return obj


def test_live_clearance(iface, monkeypatch):
    from utils import ipc_geometry

    box = dict(min_x=0, min_y=0, max_x=1, max_y=1)
    other = dict(box, min_x=1.5, max_x=2.5)
    a = dict(
        reference="A",
        body_bbox=box,
        courtyard_bbox=box,
        pads_bbox=box,
        silk_bbox=box,
        text_bbox=box,
        courtyardApproximate=True,
    )
    b = dict(a, reference="B", body_bbox=other, pads_bbox=other, keepout_bbox=box)
    get = MagicMock(return_value=dict(success=True, geometries=[a, b]))
    monkeypatch.setattr(ipc_geometry, "component_geometry", get)
    result = iface.handle_command(
        "check_placement_clearance", dict(refs=["A", "B"], margin=0.25, padClearance=0.3)
    )
    assert result["success"] and result["_realtime"], result
    get.assert_called_once_with(iface.ipc_board_api._board, {"refs": ["A", "B"]})
    assert result["courtyardApproximate"] and not result["clear"]
    assert result["summary"] == dict(
        courtyard_overlap=1, keepout_violation=1, silk_overlap=1, text_overlap=1, pad_clearance=1
    )
    hit = next(v for v in result["violations"] if v["type"] == "keepout_violation")
    assert (hit["a"], hit["b"]) == ("B", "A")
    assert result["violations"][-1]["bbox"]["width"] == 0.1
    check = iface._ipc_check_placement_clearance
    assert check(dict(margin=0.3, pad_clearance=0.25))["summary"].get("body_overlap") == 1
    get.return_value = dict(success=False, message="incomplete")
    assert not check({})["success"]


def test_empty_live_board(iface):
    iface.ipc_board_api._board.get_footprints.return_value = []
    result = iface.handle_command("check_placement_clearance", {})
    assert result["_realtime"] and result["clear"] and result["violations"] == []


def test_connection_error_reading_footprints_does_not_fall_back(iface):
    from kicad_api.base import ConnectionError as IPCConnectionError

    get_footprints = iface.ipc_board_api._board.get_footprints
    get_footprints.side_effect = IPCConnectionError("footprint read failed")
    result = iface.handle_command("check_placement_clearance", {})
    get_footprints.assert_called_once()
    assert not result["success"]
    assert "footprint read failed" in result["errorDetails"]
    assert not result.get("_no_open_document")


@pytest.mark.parametrize("mode", ["closed", "lost", "changed", "error"])
def test_routing(iface, mode):
    from kicad_api.base import ConnectionError as IPCConnectionError

    api = iface.ipc_board_api
    board = api._board
    if mode == "closed":
        iface.ipc_backend.get_open_board_path.return_value = None
    elif mode == "lost":
        api._get_board = MagicMock(side_effect=IPCConnectionError("closed"))
    elif mode == "changed":
        board.document.board_filename = "other.kicad_pcb"
    else:
        board.get_footprints.side_effect = RuntimeError("read failed")
    result = iface.handle_command("check_placement_clearance", {})
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.get_footprints.assert_not_called()
