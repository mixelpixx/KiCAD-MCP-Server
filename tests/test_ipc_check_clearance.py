"""Live clearance and file fallback."""

import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


@pytest.fixture
def iface(monkeypatch):
    from kicad_interface import KiCADInterface

    obj = KiCADInterface.__new__(KiCADInterface)
    obj.ipc_backend = MagicMock()
    obj.ipc_backend.get_open_board_path.return_value = "/board.kicad_pcb"
    obj.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    board = MagicMock()
    board.document = NS(project=NS(path="/"), board_filename="board.kicad_pcb")
    snapshot_board = MagicMock()
    monkeypatch.setattr(
        "utils.ipc_snapshot._snapshot_board", lambda source: (MagicMock(), snapshot_board)
    )
    obj.ipc_board_api._board = board
    board.snapshot_board = snapshot_board
    obj.use_ipc = True
    obj.board = None
    obj._try_enable_ipc_backend = lambda force=False: False
    obj.command_routes = {"check_clearance": lambda params: dict(success=True, source="file")}

    def snapshot(filename, include_project):
        assert include_project
        Path(filename).write_bytes(b"live")
        Path(filename).with_suffix(".kicad_pro").write_text(
            json.dumps(dict(board=dict(design_settings=dict(rules=dict(min_clearance=0.5)))))
        )

    board.snapshot_board.save_as.side_effect = snapshot
    board.get_footprints.return_value = [
        NS(
            reference_field=NS(text=NS(value="R1")),
            id=NS(value="fp"),
            definition=NS(pads=[NS(id=NS(value="p"))]),
        )
    ]
    board.get_item_bounding_box.side_effect = lambda item, include_text=False: NS(
        pos=NS(x=0 if include_text else 1300000, y=0 if include_text else 1400000),
        size=NS(x=1000000, y=1000000),
    )
    return obj


PAIR = dict(item1=dict(type="component", reference="R1"), item2=dict(type="pad", id="p"))


def test_diagonal_at_limit(iface):
    r = iface.handle_command("check_clearance", PAIR)
    assert r["success"] and r["_realtime"], r
    assert r["actualClearance"] == r["requiredClearance"] == 0.5 and r["meetsRequirement"]
    assert r["unit"] == "mm"
    iface.ipc_board_api._board.get_footprints.assert_called_once()


@pytest.mark.parametrize(
    "identifiers, error",
    [
        (dict(reference="R1", id="second"), None),
        (dict(reference="R1", id="other"), "does not match"),
        (dict(reference="R1"), "ambiguous"),
        (dict(reference="R1", id="missing"), "not found"),
    ],
)
def test_duplicate_component_references(iface, identifiers, error):
    board = iface.ipc_board_api._board
    footprints = board.get_footprints.return_value
    for uid, ref in [("second", "R1"), ("other", "R2")]:
        footprints.append(
            NS(id=NS(value=uid), reference_field=NS(text=NS(value=ref)), definition=NS(pads=[]))
        )
    params = dict(PAIR, item1=dict(type="component", **identifiers))
    result = iface.handle_command("check_clearance", params)
    if error is None:
        assert result["success"], result
        assert board.get_item_bounding_box.call_args_list[0].args[0] is footprints[1]
    else:
        assert not result["success"] and result["message"] == "Could not resolve item1"
        assert error in result["errorDetails"]
        board.get_item_bounding_box.assert_not_called()
        board.snapshot_board.save_as.assert_not_called()


def test_connection_error_saving_snapshot_does_not_fall_back(iface):
    from kicad_api.base import ConnectionError as IPCConnectionError

    save_as = iface.ipc_board_api._board.snapshot_board.save_as
    save_as.side_effect = IPCConnectionError("snapshot failed")
    result = iface.handle_command("check_clearance", PAIR)
    save_as.assert_called_once()
    assert not result["success"]
    assert "snapshot failed" in result["errorDetails"]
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
        board.snapshot_board.save_as.side_effect = RuntimeError("read failed")
    result = iface.handle_command("check_clearance", PAIR)
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.snapshot_board.save_as.assert_not_called()


@pytest.mark.parametrize("kind", ["via", "track"])
def test_overlap(iface, kind):
    board = iface.ipc_board_api._board
    getattr(board, "get_" + kind + "s").return_value = [NS(id=NS(value="x"))]
    spec = dict(type=kind, id="x")
    r = iface.handle_command("check_clearance", dict(item1=spec, item2=spec))
    assert r["success"] and r["actualClearance"] == 0 and not r["meetsRequirement"]
    board.get_footprints.assert_not_called()


@pytest.mark.parametrize(
    "spec",
    [
        dict(type="zone"),
        dict(type="text", id="p"),
        dict(type="component"),
        dict(type="via", id="p"),
    ],
)
def test_invalid_item(iface, spec):
    r = iface.handle_command("check_clearance", dict(PAIR, item2=spec))
    assert not r["success"] and r["message"] == "Could not resolve item2"
    iface.ipc_board_api._board.snapshot_board.save_as.assert_not_called()


def test_empty_zone(iface):
    board = iface.ipc_board_api._board
    board.get_zones.return_value = [NS(id=NS(value="z"), proto=NS(outline=NS(polygons=[])))]
    r = iface.handle_command("check_clearance", dict(PAIR, item2=dict(type="zone", id="z")))
    assert not r["success"] and "outline" in r["errorDetails"]


def test_missing_bounds(iface):
    iface.ipc_board_api._board.get_item_bounding_box.side_effect = lambda *a, **kw: None
    assert not iface.handle_command("check_clearance", PAIR)["success"]


def test_pinned_other_board(iface):
    iface.session_backend = "ipc"
    iface.session_board_path = "/pinned.kicad_pcb"
    r = iface.handle_command("check_clearance", PAIR)
    assert r.get("source") == "file" and not r["_realtime"], r
    iface.ipc_board_api._board.snapshot_board.save_as.assert_not_called()


@pytest.mark.parametrize("bad", [True, -1, None, float("nan")])
def test_bad_minimum(iface, bad):
    def save(filename, include_project):
        Path(filename).write_bytes(b"live")
        Path(filename).with_suffix(".kicad_pro").write_text(
            json.dumps(dict(board=dict(design_settings=dict(rules=dict(min_clearance=bad)))))
        )

    iface.ipc_board_api._board.snapshot_board.save_as.side_effect = save
    r = iface.handle_command("check_clearance", PAIR)
    assert not r["success"] and "min_clearance" in r["errorDetails"]
