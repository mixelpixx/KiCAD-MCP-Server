"""Live courtyard checks and file fallback."""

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
        "check_courtyard_overlaps": lambda params: dict(success=True, source="file")
    }
    return obj


def test_live_outlines(iface):
    bt = pytest.importorskip("kipy.board_types")
    from kipy.geometry import Vector2

    def fp(ref, *rows):
        items = []
        for y in rows:
            for x1, y1, x2, y2 in [
                (0, y, 4, y),
                (4, y, 4, y + 2),
                (4, y + 2, 0, y + 2),
                (0, y + 2, 0, y),
            ]:
                s = bt.BoardSegment()
                s.layer = bt.BoardLayer.BL_B_CrtYd
                s.start = Vector2.from_xy(x1 * 1000000, y1 * 1000000)
                s.end = Vector2.from_xy(x2 * 1000000, y2 * 1000000)
                items.append(s)
        return NS(
            reference_field=NS(text=NS(value=ref)),
            definition=NS(items=items),
            position=Vector2.from_xy(0, 0),
            orientation=NS(degrees=0),
        )

    board = iface.ipc_board_api._board
    board.get_footprints.return_value = [fp("A", 0, 8), fp("B", 4)]

    def query(**kwargs):
        return iface.handle_command(
            "check_courtyard_overlaps", dict(board_outline=dict(x1=0, y1=0, x2=5, y2=9), **kwargs)
        )

    result = query()
    assert result["success"] and result["_realtime"] and result["courtyardApproximate"], result
    assert result["overlaps"] == [] and result["boundary_violations"][0]["ref"] == "A"
    assert query(positions={"B": [0, -4]})["summary"]["overlap_count"] == 1
    assert query(positions={"B": [0, 0, 90]})["boundary_violations"][-1]["exceeds"]["top"] > 3.9
    assert query(margin=1.1, include_boundary=False)["summary"]["overlap_count"] == 1
    assert query(refs=[])["summary"]["checked"] == 0
    assert not query(positions={"A": [1]})["success"]
    board.get_shapes.assert_not_called()
    board.update_items.assert_not_called()

    # Disconnected, unfinished linework cannot safely define an empty gap.
    incomplete = fp("A", 0, 8)
    incomplete.definition.items = incomplete.definition.items[::4]
    board.get_footprints.return_value = [incomplete, fp("B", 4)]
    assert query()["summary"]["overlap_count"] == 1


@pytest.mark.parametrize("mixed", [False, True])
def test_footprint_edges_extend_board_outline(iface, mixed):
    bt = pytest.importorskip("kipy.board_types")
    board = iface.ipc_board_api._board
    edge = NS(layer=bt.BoardLayer.BL_Edge_Cuts)
    board.get_shapes.return_value = [edge] if mixed else []
    board.get_footprints.return_value = [
        NS(
            reference_field=NS(text=NS(value="J1")),
            definition=NS(shapes=[edge, NS(layer=bt.BoardLayer.BL_F_Cu)]),
        )
    ]
    board.get_item_bounding_box.return_value = [
        NS(min=NS(x=x * 1000000, y=0), max=NS(x=right * 1000000, y=1000000))
        for x, right in ([(0, 10), (10, 15)] if mixed else [(0, 15)])
    ]
    result = iface.handle_command("check_courtyard_overlaps", {"refs": []})
    assert result["success"], result
    assert result["summary"]["board_outline_mm"] == dict(x1=0, y1=0, x2=15, y2=1, unit="mm")
    board.get_footprints.assert_called_once_with()


def test_missing_fallback_box_is_an_error(iface):
    board = iface.ipc_board_api._board
    board.get_footprints.return_value = [
        NS(reference_field=NS(text=NS(value="R1")), definition=NS(items=[], shapes=[]))
    ]
    board.get_shapes.return_value = []
    board.get_item_bounding_box.return_value = []
    result = iface.handle_command("check_courtyard_overlaps", {})
    assert not result["success"] and "Incomplete" in result["errorDetails"]


def test_connection_error_reading_footprints_does_not_fall_back(iface):
    from kicad_api.base import ConnectionError as IPCConnectionError

    get_footprints = iface.ipc_board_api._board.get_footprints
    get_footprints.side_effect = IPCConnectionError("footprint read failed")
    result = iface.handle_command("check_courtyard_overlaps", {})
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
    result = iface.handle_command("check_courtyard_overlaps", {})
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.get_footprints.assert_not_called()
