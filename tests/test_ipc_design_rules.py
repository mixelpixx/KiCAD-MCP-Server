"""Live design rules and file fallback."""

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
    obj.command_routes = {"get_design_rules": lambda params: dict(success=True, source="file")}
    return obj


@pytest.fixture
def project():
    rules = dict(
        min_clearance=0,
        min_track_width=0.1,
        min_via_diameter=0.2,
        min_via_annular_width=0.3,
        min_microvia_diameter=0.4,
        min_microvia_drill=0.5,
        min_through_hole_diameter=0.6,
        min_hole_clearance=0.7,
        min_hole_to_hole=0.8,
        min_copper_edge_clearance=0.9,
        min_silk_clearance=1,
    )
    return dict(
        board=dict(design_settings=dict(rules=rules)),
        net_settings=dict(
            classes=[
                dict(name="Power", track_width=9),
                dict(name="Default", track_width=0.25, via_diameter=0.75, via_drill=0.35),
            ]
        ),
    )


def test_snapshot(iface, project):
    paths = []

    def save(filename, include_project):
        assert include_project is True
        paths.append(Path(filename))
        Path(filename).write_bytes(b"live")

        paths[0].with_suffix(".kicad_pro").write_text(json.dumps(project), encoding="utf-8-sig")

    board = iface.ipc_board_api._board
    board.snapshot_board.save_as.side_effect = save
    result = iface.handle_command("get_design_rules", {})
    assert result["success"] and result["_realtime"], result
    assert result["routingSizesSource"] == "Default netclass"
    assert result["rules"] == dict(
        clearance=0,
        trackWidth=0.25,
        minTrackWidth=0.1,
        viaDiameter=0.75,
        viaDrill=0.35,
        minViaDiameter=0.2,
        viasMinAnnularWidth=0.3,
        microViaDiameter=0.4,
        microViaDrill=0.5,
        minMicroViaDiameter=0.4,
        minMicroViaDrill=0.5,
        minThroughDrill=0.6,
        holeClearance=0.7,
        holeToHoleMin=0.8,
        copperEdgeClearance=0.9,
        silkClearance=1,
    )
    assert len(paths) == 1 and not paths[0].parent.exists()
    board.save.assert_not_called()


@pytest.mark.parametrize("bad", [None, True, "0.2", float("nan"), float("inf")])
def test_invalid_snapshot(iface, project, bad):
    project["board"]["design_settings"]["rules"]["min_clearance"] = bad

    def save(filename, include_project):
        Path(filename).write_bytes(b"live")
        Path(filename).with_suffix(".kicad_pro").write_text(json.dumps(project))

    iface.ipc_board_api._board.snapshot_board.save_as.side_effect = save
    result = iface.handle_command("get_design_rules", {})
    assert not result["success"] and "min_clearance" in result["errorDetails"]


def test_missing_project(iface):
    assert not iface.handle_command("get_design_rules", {})["success"]


def test_connection_error_saving_snapshot_does_not_fall_back(iface):
    from kicad_api.base import ConnectionError as IPCConnectionError

    save_as = iface.ipc_board_api._board.snapshot_board.save_as
    save_as.side_effect = IPCConnectionError("snapshot failed")
    result = iface.handle_command("get_design_rules", {})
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
    result = iface.handle_command("get_design_rules", {})
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.snapshot_board.save_as.assert_not_called()
