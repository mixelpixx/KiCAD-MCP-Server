"""Copy planning, reference allocation and all-or-nothing IPC creation."""

from unittest.mock import MagicMock

import pytest

from commands.ipc_component_copies import _array, create_copies, normalize_copy_params

pytestmark = pytest.mark.unit


@pytest.fixture
def board():
    types = pytest.importorskip("kipy.board_types")
    if not hasattr(types.FootprintInstance, "clone"):
        pytest.skip("Footprint cloning requires kicad-python 0.8+")
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    api = MagicMock()
    fp = types.FootprintInstance()
    fp.proto.id.value = "original"
    fp.proto.symbol_path.path.add(value="symbol")
    fp.layer = BoardLayer.BL_F_Cu
    fp.reference_field.text.value = "R1"
    fp.position = Vector2.from_xy(10000000, 20000000)
    api.get_footprints.return_value = [fp]
    api.get_layer_name.return_value = "Top"

    def create(items):
        for item in items:
            item.proto.id.value = item.reference_field.text.value
        return list(reversed(items))

    api.create_items.side_effect = create
    return api


def test_duplicate_unsaved_source(board):
    result = create_copies(
        board,
        {"reference": "R1", "newReference": "R2", "count": 2, "offset": {"x": 1, "unit": "mil"}},
        array=False,
    )
    assert result["success"], result
    assert [row["reference"] for row in result["components"]] == ["R2", "R3"]
    assert result["component"]["position"]["x"] == 10.0254
    assert board.get_footprints.return_value[0].proto.symbol_path.path
    assert not board.create_items.call_args.args[0][0].proto.symbol_path.path
    board.push_commit.assert_called_once()
    board.save.assert_not_called()


@pytest.mark.parametrize("extra", [{"newReference": "R1"}, {"count": 0}, {"count": 1.5}])
def test_invalid_request_never_creates(board, extra):
    assert not create_copies(board, {"reference": "R1", **extra}, array=False)["success"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("failure", ["partial", "reused_id", "timeout"])
def test_failed_create_drops_commit(board, failure):
    def create(items):
        if failure == "timeout":
            raise TimeoutError("reply lost")
        if failure == "partial":
            return items[:1]
        items[0].proto.id.value = "original"
        return items

    board.create_items.side_effect = create
    result = create_copies(board, {"sourceReference": "R1", "count": 2}, array=False)
    assert not result["success"]
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    board.push_commit.assert_not_called()


def test_grid_aliases_and_numbering():
    rows = list(
        _array(
            dict(
                startReference="C10",
                startPosition={"x": 10, "y": 20},
                columns=2,
                rows=2,
                columnSpacing=2,
                rowSpacing=3,
            )
        )
    )
    assert rows[-1] == ("C13", 12000000, 23000000, 0)


def test_circular_array_uses_flat_coordinates():
    rows = list(
        _array(dict(pattern="circular", startX=10, startY=10, count=4, radius=2, startNumber=7))
    )
    assert rows[1] == ("U8", 10000000, 12000000, 90)


def test_grid_product_limit_applies_before_loading_a_library():
    with pytest.raises(ValueError, match="1000"):
        normalize_copy_params(dict(componentId="Lib:R", rows=1000, columns=1000), array=True)


def test_aliases_do_not_mutate_input():
    params = dict(footprint="Lib:R", rows=2, columns=2, startX=1, startY=2, startNumber=7)
    normalized = normalize_copy_params(params, array=True)
    assert normalized["componentId"] == "Lib:R" and normalized["startReference"] == "U7"
    assert normalized["startPosition"] == {"x": 1, "y": 2, "unit": "mm"}
    assert "componentId" not in params
    dup = normalize_copy_params(dict(sourceReference="R2", offsetY=3), array=False)
    assert dup["reference"] == "R2" and dup["offset"] == {"x": 0, "y": 3}


def test_pinned_board_mismatch_does_not_touch_cached_or_new_board(tmp_path):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.session_board_path = str(tmp_path / "old.kicad_pcb")
    iface.ipc_board_api = MagicMock()
    live = iface.ipc_board_api._kicad.get_board.return_value
    live.document.project.path = str(tmp_path)
    live.document.board_filename = "new.kicad_pcb"
    assert not iface._ipc_duplicate_component({"reference": "R1"})["success"]
    iface.ipc_board_api._get_board.assert_not_called()
    live.begin_commit.assert_not_called()


def test_file_array_rollback_after_second_placement(monkeypatch):
    from commands import component

    api = MagicMock()
    api.FindFootprintByReference.return_value = None
    old, new = MagicMock(), MagicMock()
    old.m_Uuid.AsString.return_value = "old"
    new.m_Uuid.AsString.return_value = "new"
    api.GetFootprints.side_effect = [[old], [old, new]]
    commands = component.ComponentCommands(api, object())
    commands.place_component = MagicMock(
        side_effect=[{"success": True, "component": {}}, {"success": False, "message": "failed"}]
    )
    delete = MagicMock()
    monkeypatch.setattr(component, "delete_board_item", delete)
    result = commands.place_component_array(
        dict(footprint="Lib:R", rows=1, columns=2, startX=0, startY=0, spacingX=3, spacingY=1)
    )
    assert not result["success"]
    delete.assert_called_once_with(api, new)


def test_back_array_flips_template_before_creation(board, monkeypatch):
    from commands import array_template
    from kipy.proto.board.board_types_pb2 import BoardLayer

    board.get_layer_by_name.return_value = BoardLayer.BL_B_Cu
    template = board.get_footprints.return_value[0].clone()
    template.layer = BoardLayer.BL_B_Cu
    loader = MagicMock(return_value=template)
    monkeypatch.setattr(array_template, "library_item", loader)
    result = create_copies(
        board,
        dict(
            footprint="Lib:R",
            rows=1,
            columns=1,
            startX=2,
            startY=3,
            spacingX=1,
            spacingY=2,
            rotation=30,
            layer="B.Cu",
        ),
        array=True,
    )
    assert result["success"], result
    loader.assert_called_once_with(board, "Lib:R", True)
    assert result["components"][0]["rotation"] == 150
    board.flip_items.assert_not_called()
