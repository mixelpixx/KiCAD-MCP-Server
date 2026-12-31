from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from commands import ipc_edit_component as edit

pytestmark = pytest.mark.unit


@pytest.fixture
def board():
    bt = pytest.importorskip("kipy.board_types")
    api = MagicMock()
    fp = bt.FootprintInstance()
    fp.id.value = "original"
    fp.reference_field.text.id.value = "ref"
    fp.reference_field.text.value = "R1"
    fp.value_field.text.id.value = "val"
    fp.value_field.text.value = "10k"
    api.get_footprints.return_value = [fp]
    api.get_items_by_id.return_value = [fp]
    return api


@pytest.mark.parametrize(
    "extra", [{"footprint": "Lib:A"}, {"value": ""}, {"newReference": " "}, {}]
)
def test_invalid_or_mixed_request_is_atomic(board, extra):
    with pytest.raises(ValueError):
        edit.edit_live_fields(board, {"reference": "R1", **extra}, lambda: None)
    board.begin_commit.assert_not_called()


def test_conflicting_reference(board):
    other = deepcopy(board.get_footprints.return_value[0])
    other.id.value = "other"
    other.reference_field.text.value = "R2"
    board.get_footprints.return_value.append(other)
    with pytest.raises(ValueError, match="already in use"):
        edit.edit_live_fields(board, dict(reference="R1", newReference="r2"), lambda: None)
    board.begin_commit.assert_not_called()


def test_noop_does_not_open_commit(board):
    result = edit.edit_live_fields(board, dict(reference="R1", value="10k"), lambda: None)
    assert result["success"] and not result["committed"]
    board.begin_commit.assert_not_called()


def test_second_field_rejected(board, monkeypatch):
    send = MagicMock(side_effect=[None, RuntimeError("rejected")])
    monkeypatch.setattr(edit, "_send", send)
    result = edit.edit_live_fields(
        board, dict(reference="R1", newReference="R2", value="1k"), lambda: None
    )
    assert not result["success"] and result["committed"] is False
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    board.push_commit.assert_not_called()
    board.save.assert_not_called()


@pytest.mark.parametrize("mode", ["ok", "lost", "cancel", "read", "changed"])
def test_commit_outcome(board, mode, monkeypatch):
    original = board.get_footprints.return_value[0]
    expected = deepcopy(original)
    expected.reference_field.text.value = "R2"
    expected.value_field.text.value = "1k"
    send = MagicMock()
    monkeypatch.setattr(edit, "_send", send)

    def push(*args):
        if mode != "cancel":
            board.get_items_by_id.return_value = [expected]
        if mode == "read":
            board.get_items_by_id.side_effect = TimeoutError()
        if mode == "changed":
            expected.value_field.text.value = "unexpected"
        if mode in ("lost", "cancel"):
            raise TimeoutError()

    board.push_commit.side_effect = push
    if mode == "lost":
        board.drop_commit.side_effect = RuntimeError("no active commit")
    result = edit.edit_live_fields(
        board, dict(reference="R1", newReference="R2", value="1k"), lambda: None
    )
    assert result["success"] is (mode == "ok")
    assert send.call_count == 2
    board.push_commit.assert_called_once()
    if mode == "lost":
        assert result["committed"] is None and result["observedState"] == "requested"
    else:
        assert result["committed"] is (mode != "cancel")


def test_edit_component_json_contract():
    from schemas.tool_schemas import TOOL_SCHEMAS

    validate = (
        pytest.importorskip("jsonschema")
        .Draft7Validator(TOOL_SCHEMAS["edit_component"]["inputSchema"])
        .is_valid
    )
    for extra in [dict(newReference="R2"), dict(value="10 k"), dict(footprint="Lib:R")]:
        assert validate(dict(reference="R1", **extra))
    for extra in [{}, dict(newReference="R 2"), dict(value=" ")]:
        assert not validate(dict(reference="R1", **extra))
