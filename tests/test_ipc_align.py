"""Alignment in the live editor: integer planning and one undoable change."""

from unittest.mock import MagicMock

import pytest
from commands.alignment import align_live
from commands.alignment import plan_alignment as _plan

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("key", ["alignment", "alignmentType", "direction"])
def test_vertical_aliases_and_integer_remainder(key):
    points = {"C": (1, 21), "A": (6, 0), "B": (3, 5)}
    _, _, targets = _plan(points, {key: "vertical", "distribution": "equal"}, None)
    assert list(targets.items()) == [("A", (3, 0)), ("B", (3, 10)), ("C", (3, 21))]


def test_spacing_keeps_reference_fixed():
    points = {"A": (1, 2), "B": (3, 4), "C": (7, 9)}
    _, _, targets = _plan(points, {"spacing": 0.1, "referenceComponent": "B"}, None)
    assert targets == {"A": (-99997, 4), "B": (3, 4), "C": (100003, 4)}


def test_edge_uses_two_mm_inset():
    _, _, targets = _plan(
        {"A": (1, 2), "B": (3, 4)},
        {"alignment": "edge", "edge": "right"},
        lambda: (0, 0, 8000000, 9000000),
    )
    assert targets == {"A": (6000000, 2), "B": (6000000, 4)}


def test_grid_collision_rejected():
    with pytest.raises(ValueError, match="same point"):
        _plan({"A": (1, 2), "B": (3, 4)}, {"alignmentType": "grid", "spacing": 1}, None)


@pytest.fixture
def board():
    types = pytest.importorskip("kipy.board_types")
    from kipy.geometry import Vector2

    api = MagicMock()
    parts = []
    for i, ref in enumerate(["R1", "R2", "R3"]):
        fp = types.FootprintInstance()
        fp.proto.id.value = ref
        fp.reference_field.text.value = ref
        fp.position = Vector2.from_xy(i * 1000000, i * 2000000)
        parts.append(fp)
    api.get_footprints.return_value = parts
    api.update_items.side_effect = lambda updates: updates[::-1]
    return api


def test_only_changed_footprints_written(board):
    result = align_live(board, {"references": ["R3", "R1", "R2"]})
    assert result["success"], result
    assert result["updatedReferences"] == ["R1", "R3"]
    board.update_items.assert_called_once()
    board.push_commit.assert_called_once()
    board.save.assert_not_called()


def test_partial_update_drops_commit(board):
    board.update_items.side_effect = lambda items: items[:1]
    result = align_live(board, {"references": ["R1", "R2", "R3"]})
    assert not result["success"]
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    board.push_commit.assert_not_called()


@pytest.mark.parametrize("refs", [["R1", "R1"], ["R1", "missing"], ["R1"]])
def test_invalid_references_never_start_commit(board, refs):
    assert not align_live(board, {"references": refs})["success"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize(
    "params",
    [
        {"direction": "horizontal"},
        {"alignment": "horizontal", "distribution": "equal"},
        {"alignmentType": "edge", "edge": "top"},
    ],
)
def test_coincident_targets_refused(params):
    with pytest.raises(ValueError, match="same point"):
        _plan({"A": (1, 2), "B": (1, 4)}, params, lambda: (0, 0, 8000000, 9000000))


def test_file_rollback_continues_when_one_restore_fails(monkeypatch):
    from types import SimpleNamespace

    from commands import component

    monkeypatch.setattr(component.pcbnew, "VECTOR2I", lambda x, y: (x, y))
    first, second = MagicMock(), MagicMock()
    first.GetPosition.return_value = SimpleNamespace(x=1, y=2)
    second.GetPosition.return_value = SimpleNamespace(x=3, y=4)
    first.IsLocked.return_value = second.IsLocked.return_value = False
    second.SetPosition.side_effect = RuntimeError("write failed")
    api = MagicMock()
    api.FindFootprintByReference.side_effect = [first, second]
    result = component.ComponentCommands(api, object()).align_components(
        {"references": ["A", "B"], "direction": "vertical"}
    )
    assert not result["success"] and "rollback unconfirmed for B" in result["errorDetails"]
    first.SetPosition.assert_called_with(first.GetPosition.return_value)


def test_file_autosave_and_live_dispatch_are_registered():
    from kicad_interface import KiCADInterface

    assert "align_components" in KiCADInterface._BOARD_MUTATING_COMMANDS
    assert "align_components" in KiCADInterface.IPC_CAPABLE_COMMANDS
    assert "align_components" not in KiCADInterface._BOARD_EDITS_WITHOUT_IPC


def test_ambiguous_push_and_drop_reported(board):
    board.push_commit.side_effect = TimeoutError("push lost")
    board.drop_commit.side_effect = TimeoutError("drop lost")
    result = align_live(board, {"references": ["R1", "R2"]})
    assert not result["success"] and "rollback unconfirmed" in result["errorDetails"]
    board.save.assert_not_called()
