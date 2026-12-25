"""Batch moves validate first, then use a single editor transaction."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

kbt = pytest.importorskip("kipy.board_types")
from commands.ipc_batch_move import batch_move  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402

pytestmark = pytest.mark.unit


@pytest.fixture
def board(tmp_path, monkeypatch):
    api = MagicMock()
    monkeypatch.setattr("utils.ipc_snapshot._snapshot_board", lambda board: (MagicMock(), board))
    api.document.project.path = str(tmp_path)
    api.document.board_filename = "test.kicad_pcb"
    path = tmp_path / api.document.board_filename
    path.write_text("old")
    api.save_as.side_effect = lambda name, **kwargs: Path(name).write_text("new")
    api.save.side_effect = lambda: path.write_text("new")
    parts = []
    for ref in ("R1", "R2"):
        fp = kbt.FootprintInstance()
        fp.proto.id.value = ref
        fp.reference_field.text.value = ref
        fp.layer = BoardLayer.BL_F_Cu
        parts.append(fp)
    api.get_footprints.return_value = parts
    api.get_layer_name.return_value = "Top"
    api.update_items.side_effect = lambda updates: list(reversed(updates))
    return api


MOVES = {"R1": {"x": 1, "y": 2}, "R2": {"position": {"x": 3, "y": 4, "unit": "mil"}}}


def test_one_commit_in_input_order(board):
    result = batch_move(board, {"moves": MOVES, "save": True})
    assert result["success"] and result["saved"], result
    assert [row["reference"] for row in result["moved"]] == ["R1", "R2"]
    assert result["moved"][1]["layer"] == "Top"
    assert board.update_items.call_args.args[0][1].position.x == 76200
    board.begin_commit.assert_called_once()
    board.update_items.assert_called_once()
    board.push_commit.assert_called_once()
    board.save.assert_called_once()


@pytest.mark.parametrize("bad", [{"x": 2}, {"x": 1, "y": 2, "rot": "nan"}, {"x": 1e9, "y": 0}])
def test_invalid_second_move_does_not_begin_commit(board, bad):
    result = batch_move(board, {"moves": {**MOVES, "R2": bad}})
    assert not result["success"]
    board.begin_commit.assert_not_called()
    board.save.assert_not_called()


def test_dry_run_and_duplicate_references(board):
    assert batch_move(board, {"placements": MOVES, "dryRun": True})["dryRun"]
    board.get_footprints.return_value.append(board.get_footprints.return_value[0])
    assert not batch_move(board, {"moves": MOVES})["success"]
    board.begin_commit.assert_not_called()


def test_partial_update_drops_entire_commit(board):
    board.update_items.side_effect = lambda items: items[:1]
    result = batch_move(board, {"moves": MOVES})
    assert not result["success"]
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    board.push_commit.assert_not_called()
    board.save.assert_not_called()


def test_save_failure_is_not_a_failed_move(board):
    board.save.side_effect = RuntimeError("write failed")
    result = batch_move(board, {"moves": MOVES, "save": True})
    assert result["success"] and not result["saved"] and result["warnings"]
    board.push_commit.assert_called_once()
    board.drop_commit.assert_not_called()


def test_ipc_persistence_requires_opt_in(board):
    result = batch_move(board, {"moves": MOVES})
    assert result["success"] and not result["saved"] and result["warnings"]
    board.save.assert_not_called()


def test_empty_save_reply_is_not_proof_of_persistence(board):
    board.save.side_effect = lambda: None
    result = batch_move(board, {"moves": MOVES, "save": True})
    assert result["success"] and not result["saved"]
    assert "snapshot" in result["autoSave"]["error"]
    board.drop_commit.assert_not_called()


@pytest.mark.parametrize("drop_failed", [False, True])
def test_failed_push_attempts_rollback(board, drop_failed):
    board.push_commit.side_effect = TimeoutError("push timed out")
    if drop_failed:
        board.drop_commit.side_effect = TimeoutError("unreachable")
    result = batch_move(board, {"moves": MOVES, "save": True})
    assert not result["success"]
    assert ("rollback unconfirmed" in result["errorDetails"]) == drop_failed
    board.drop_commit.assert_called_once()
    board.save.assert_not_called()


@pytest.mark.parametrize("fail_second", [True, False])
def test_flip_preview_is_discarded_before_updates(board, fail_second):
    board.get_layer_by_name.return_value = BoardLayer.BL_B_Cu
    board.begin_commit.side_effect = ["preview", "move"]

    def flip(fp):
        if fail_second and fp.reference_field.text.value == "R2":
            raise RuntimeError("flip failed")
        fp.layer = BoardLayer.BL_B_Cu
        return [fp]

    board.flip_items.side_effect = flip
    moves = {ref: dict(spec, layer="B.Cu") for ref, spec in MOVES.items()}
    result = batch_move(board, {"moves": moves})
    board.drop_commit.assert_called_once_with("preview")
    if fail_second:
        assert not result["success"] and "flip failed" in result["errorDetails"]
        board.update_items.assert_not_called()
        board.push_commit.assert_not_called()
    else:
        assert result["success"], result
        board.push_commit.assert_called_once_with("move", "Moved 2 components")
