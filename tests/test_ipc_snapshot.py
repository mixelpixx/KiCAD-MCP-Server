"""The shared helper that copies the open board to a temporary folder."""

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from utils.ipc_snapshot import board_snapshot

from utils import ipc_snapshot

pytestmark = pytest.mark.unit


@pytest.fixture
def board(monkeypatch):
    live = MagicMock()
    live.document = NS(project=NS(path="/p"), board_filename="amp.kicad_pcb")
    live._kicad = NS(_socket_path="ipc://active", _kicad_token="session", _timeout_ms=2000)
    live.client = MagicMock()
    live.copy = MagicMock()
    live.copy.save_as.side_effect = lambda path, include_project: Path(path).write_text("board")
    monkeypatch.setitem(sys.modules, "kipy.board", NS(Board=MagicMock(return_value=live.copy)))
    monkeypatch.setitem(sys.modules, "kipy.client", NS(KiCadClient=live.client))
    return live


@pytest.mark.parametrize("project", [True, False])
def test_copy_is_named_like_the_board_and_removed(board, project):
    with board_snapshot(board, include_project=project) as path:
        assert path.name == "amp.kicad_pcb" and path.read_text() == "board"
        (path.parent / "amp.kicad_dru").write_text("rules")
    assert not path.parent.exists()
    assert board.copy.save_as.call_args.kwargs == {"include_project": project}


def test_shared_client_is_not_used_or_changed(board):
    with board_snapshot(board):
        pass
    kwargs = board.client.call_args.kwargs
    assert kwargs["socket_path"] == "ipc://active" and kwargs["kicad_token"] == "session"
    assert kwargs["timeout_ms"] == ipc_snapshot.SNAPSHOT_TIMEOUT_MS
    assert board._kicad._timeout_ms == 2000
    board.save_as.assert_not_called()
    board.client.return_value._conn.close.assert_called_once_with()


def test_timeout_is_reported_when_the_folder_cannot_be_deleted(board, monkeypatch):
    real = shutil.rmtree

    def locked(path, ignore_errors=False):
        real(path)
        if not ignore_errors:
            raise OSError("The directory name is invalid")

    monkeypatch.setattr(shutil, "rmtree", locked)
    board.copy.save_as.side_effect = TimeoutError("Timed out")
    with pytest.raises(TimeoutError, match="Timed out"):
        with board_snapshot(board):
            pytest.fail("no copy was written")
    board.client.return_value._conn.close.assert_called_once_with()


@pytest.mark.parametrize("write", [lambda path, include_project: None, lambda *a, **k: False])
def test_missing_copy_is_an_error(board, write):
    board.copy.save_as.side_effect = write
    with pytest.raises(RuntimeError, match="did not write a copy"):
        with board_snapshot(board):
            pytest.fail("no copy was written")


def test_error_in_the_caller_still_cleans_up(board):
    with pytest.raises(ValueError):
        with board_snapshot(board) as path:
            raise ValueError("caller failed")
    assert not path.parent.exists()


@pytest.mark.parametrize("timeout", [False, True])
def test_board_as_string_uses_dedicated_client(board, timeout):
    if timeout:
        board.copy.get_as_string.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            ipc_snapshot.board_as_string(board)
    else:
        board.copy.get_as_string.return_value = "(kicad_pcb)"
        assert ipc_snapshot.board_as_string(board) == "(kicad_pcb)"
    kwargs = board.client.call_args.kwargs
    assert kwargs["socket_path"] == "ipc://active" and kwargs["kicad_token"] == "session"
    assert kwargs["timeout_ms"] == 60000
    assert board._kicad._timeout_ms == 2000
    board.get_as_string.assert_not_called()
    board.client.return_value._conn.close.assert_called_once_with()
