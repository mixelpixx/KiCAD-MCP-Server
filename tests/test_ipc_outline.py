"""Board geometry and live-command contracts, without pcbnew objects."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from commands.board.outline_geometry import mounting_hole, outline_geometry
from kicad_api import outline
from kipy.board_types import BoardLayer, BoardSegment
from kipy.geometry import Vector2
from kipy.proto.common.commands.editor_commands_pb2 import DeleteItemsResponse, ItemDeletionStatus
from kipy.proto.common.types import ItemRequestStatus

pytestmark = pytest.mark.unit


def test_imports_without_pcbnew():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
sys.path.insert(0,sys.argv[1])
from commands.board.outline import BoardOutlineCommands
from kicad_api.outline import outline_geometry
assert len(outline_geometry({'width': 20, 'height': 10})[0])==4
assert 'pcbnew' not in sys.modules
""",
            str(Path(__file__).resolve().parents[1] / "python"),
        ],
        check=True,
    )


@pytest.mark.parametrize("r,count", [(0, 4), (2, 8), (5, 6)])
def test_closed_rectangle(r, count):
    edges, metadata = outline_geometry(
        {"shape": "rectangle", "params": {"x": -4, "y": 3, "width": 20, "height": 10, "radius": r}}
    )
    assert len(edges) == count
    assert metadata["center"] == {"x": 6, "y": 8, "unit": "mm"}
    assert all(
        edge.start != edge.end and edge.start == edges[i - 1].end for i, edge in enumerate(edges)
    )
    if r == 2:
        assert edges[1] == ("arc", (14000000, 3000000), (16000000, 5000000), (15414214, 3585786))


def test_centered_odd_nm_and_absolute_polygon():
    edges, _ = outline_geometry({"centerX": 1, "centerY": 0, "width": 1.000001, "height": 2})
    assert edges[0].start == (500000, -1000000) and edges[0].end == (1500001, -1000000)
    points = [{"x": x, "y": y} for x, y in [(1, 2), (5, 2), (1, 5), (1, 2)]]
    edges, _ = outline_geometry({"shape": "polygon", "points": points, "unit": "mil", "x": 8})
    assert len(edges) == 3 and edges[-1].end == edges[0].start == (25400, 50800)


@pytest.mark.parametrize(
    "params",
    [
        {"shape": "circle", "radius": 0},
        {"shape": "circle", "radius": 100, "x": 2100},
        {"width": 5, "height": 1, "cornerRadius": 2},
        {"width": 2, "height": float("nan")},
        {"width": 2, "height": True},
        {"width": 2, "height": 1, "unit": "cm"},
        *[
            {"shape": "polygon", "points": [{"x": x, "y": y} for x, y in pts]}
            for pts in [
                [(0, 0), (1, 0), (2, 0)],
                [(0, 0), (3, 2), (0, 2), (2, 0)],
                [(0, 0), (1, 0), (1, 0), (0, 1)],
                [(0, 0), (2, 0), (1, 0), (1, 1)],
            ]
        ],
    ],
)
def test_invalid_replacement_never_starts(params):
    board = MagicMock()
    with pytest.raises(ValueError):
        outline.change_outline(board, params, replace=True)
    assert not board.mock_calls


def _line(uid, layer=BoardLayer.BL_Edge_Cuts):
    line = BoardSegment()
    line.layer = layer
    line.proto.id.value = uid
    line.start = Vector2.from_xy(0, 0)
    line.end = Vector2.from_xy(1_000_000, 0)
    return line


@pytest.fixture
def board():
    from kipy.board import DocumentSpecifier

    b = MagicMock()
    b.document = DocumentSpecifier()
    b.get_items.return_value = [_line("old"), _line("silk", BoardLayer.BL_F_SilkS)]

    def create(items):
        for i, item in enumerate(items):
            item.proto.id.value = str(i)
        return items

    b.create_items.side_effect = create
    result = DeleteItemsResponse(status=ItemRequestStatus.IRS_OK)
    result.deleted_items.add(status=ItemDeletionStatus.IDS_OK).id.value = "old"
    b.client.send.return_value = result
    return b


def test_replace_validates_before_single_commit(board):
    result = outline.change_outline(board, {"width": 20, "height": 10}, replace=True)
    assert result["cleared"] == 1 and result["segments"] == 4
    assert [i.value for i in board.client.send.call_args.args[0].item_ids] == ["old"]
    board.push_commit.assert_called_once()
    board.drop_commit.assert_not_called()
    board.save.assert_not_called()


@pytest.mark.parametrize("stage", ["create", "partial", "delete", "push", "drop"])
def test_failed_replace_aborts(board, stage):
    if stage == "create":
        board.create_items.side_effect = RuntimeError("create")
    elif stage == "partial":
        board.create_items.side_effect = lambda items: items[:-1]
    elif stage == "delete":
        board.client.send.return_value.deleted_items[0].status = ItemDeletionStatus.IDS_IMMUTABLE
    else:
        board.push_commit.side_effect = RuntimeError("push")
        if stage == "drop":
            board.drop_commit.side_effect = RuntimeError("disconnect")
    with pytest.raises(RuntimeError, match="Rollback unconfirmed" if stage == "drop" else None):
        outline.change_outline(board, {"width": 20, "height": 10}, replace=True)
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    if stage in ("create", "partial"):
        board.client.send.assert_not_called()
    if stage not in ("push", "drop"):
        board.push_commit.assert_not_called()
    board.save.assert_not_called()


@pytest.mark.parametrize(
    "change", [{"layer": "Bogus"}, {"text": "bad"}, {"width": -1}, {"end": {"x": 0, "y": 0}}]
)
def test_reject_invalid_edits_before_update(board, change):
    board.get_enabled_layers.return_value = [BoardLayer.BL_Edge_Cuts]
    with pytest.raises(ValueError):
        outline.update_graphic(board, {"uuid": "old", **change})
    board.begin_commit.assert_not_called()


def test_changed_uuid_aborts_without_changing_original(board):
    board.update_items.return_value = [_line("wrong")]
    with pytest.raises(RuntimeError, match="different graphic"):
        outline.update_graphic(board, {"uuid": "old", "width": 0.2})
    board.drop_commit.assert_called_once()
    assert board.get_items.return_value[0].attributes.stroke.width == 0


@pytest.mark.parametrize("extra", [{"plated": "false"}, {"diameter": -1}, {"padDiameter": 1}])
def test_invalid_hole(extra):
    with pytest.raises(ValueError):
        mounting_hole({"x": 0, "y": 0, "diameter": 3.2, **extra})


@pytest.mark.parametrize(
    "failure", ["disconnected", "unbound", "stale", "wrong", "conflict", "file"]
)
def test_no_file_fallback_or_wrong_board_edit(failure, tmp_path):
    from kicad_interface import KiCADInterface

    path = str(tmp_path / "board.kicad_pcb")
    other = str(tmp_path / "other.kicad_pcb")
    iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.is_connected.return_value = failure != "disconnected"
    iface.ipc_backend.get_open_board_path.return_value = path
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api._board_file_path.return_value = None if failure == "unbound" else path
    iface.ipc_board_api.get_open_board_path.return_value = other if failure == "stale" else path
    iface.session_board_path = path
    iface.session_backend = "swig" if failure == "file" else "ipc"
    iface._try_enable_ipc_backend = MagicMock()
    iface._current_board_path = lambda: path
    iface._auto_save_board = MagicMock()
    iface.command_routes = {"clear_board_outline": MagicMock()}
    result = iface.handle_command(
        "clear_board_outline",
        {
            "boardPath": other if failure == "wrong" else path,
            "pcbPath": other if failure == "conflict" else path,
        },
    )
    assert not result["success"] and (
        "board" in result["message"].lower() or "IPC unavailable" in result["message"]
    )
    iface.command_routes["clear_board_outline"].assert_not_called()
    iface.ipc_board_api._get_board.assert_not_called()
    iface._auto_save_board.assert_not_called()


@pytest.mark.parametrize("mismatch", [None, "size", "stroke_width", "bold", "angle"])
def test_board_text_checks_created_attributes(mismatch):
    from kicad_api.ipc_backend import IPCBoardAPI
    from kipy.board_types import BoardText

    client, notify = MagicMock(), MagicMock()
    board = client.get_board.return_value
    board.get_enabled_layers.return_value = [BoardLayer.BL_F_SilkS]
    board.get_as_string.return_value = '(kicad_pcb (gr_text "A" (at 1 2 30) (uuid "abc")))'

    def create(item):
        assert (item.position.x, item.position.y) == (1000000, 2000000)
        assert (item.attributes.size.x, item.attributes.size.y) == (1250000, 1250000)
        assert item.attributes.stroke_width == 175000
        assert item.attributes.bold and item.attributes.angle == 30
        created = BoardText(item.proto)
        created.id.value = "abc"
        if mismatch:
            value = Vector2.from_xy(1250000, 0) if mismatch == "size" else 0
            setattr(created.attributes, mismatch, value)
        return [created]

    board.create_items.side_effect = create
    api = IPCBoardAPI(client, notify)
    params = dict(text="A", x=1, y=2, size=1.25, thickness=0.175, rotation=30, bold=True)
    if mismatch:
        with pytest.raises(RuntimeError, match="different text"):
            api.add_text(**params)
        board.drop_commit.assert_called_once()
        board.push_commit.assert_not_called()
        notify.assert_not_called()
    else:
        assert api.add_text(**params)
        board.push_commit.assert_called_once()
        notify.assert_called_once()


@pytest.mark.parametrize(
    "invalid",
    [
        {"size": 0},
        {"size": True},
        {"thickness": -1},
        {"thickness": 1e-9},
        {"x": float("inf")},
        {"rotation": float("nan")},
        {"mirror": "false"},
        {"layer": "B.SilkS"},
        {"layer": "Unknown"},
    ],
)
def test_invalid_board_text_does_not_start_commit(invalid):
    from kicad_api.ipc_backend import IPCBoardAPI

    client = MagicMock()
    board = client.get_board.return_value
    board.get_enabled_layers.return_value = [BoardLayer.BL_F_SilkS]
    api = IPCBoardAPI(client, MagicMock())
    with pytest.raises(ValueError):
        api.add_text(**{"text": "A", "x": 1, "y": 2, **invalid})
    board.begin_commit.assert_not_called()
