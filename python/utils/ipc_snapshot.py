"""Export the board open in KiCad, unsaved edits included."""

import shutil
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Iterator, Tuple

# KiCad needs about 7 s to write an 89 MB board. The shared client gives up
# after 2 s, which is right for short requests and too short for this one.
SNAPSHOT_TIMEOUT_MS = 60000


def _snapshot_board(board: Any) -> Tuple[Any, Any]:
    """A second client for the same document, and the board seen through it.

    kipy has no timeout per request. The shared client and its timeout are left
    alone, so a KiCad that stops answering is still noticed quickly elsewhere.
    """
    from kipy.board import Board
    from kipy.client import KiCadClient

    source = board._kicad
    client = KiCadClient(
        socket_path=source._socket_path,
        client_name="kicad-mcp-snapshot",
        kicad_token=source._kicad_token,
        timeout_ms=SNAPSHOT_TIMEOUT_MS,
    )
    return client, Board(client, board.document)


@contextmanager
def _snapshot_source(board: Any) -> Iterator[Any]:
    client, source = _snapshot_board(board)
    try:
        yield source
    finally:
        with suppress(Exception):
            client._conn.close()


def board_as_string(board: Any) -> str:
    """Serialize the live document without changing the shared client's timeout."""
    with _snapshot_source(board) as source:
        return source.get_as_string()


@contextmanager
def board_snapshot(board: Any, include_project: bool = True) -> Iterator[Path]:
    """Yield the path of a copy of the live board, and delete it afterwards.

    The copy has the name of the open board and a folder of its own, so files
    that belong next to it can be added there. ``include_project`` also writes
    the ``.kicad_pro``, which holds the design rules and text variables. Raises
    if KiCad does not write the copy; the open board is never saved or changed.
    """
    name = Path(board.document.board_filename).name or "board.kicad_pcb"
    directory = tempfile.mkdtemp(prefix="kicad-mcp-")
    try:
        path = Path(directory) / name
        with _snapshot_source(board) as source:
            saved = source.save_as(str(path), include_project=include_project)
        if saved is False or not path.is_file() or not path.stat().st_size:
            raise RuntimeError("KiCad did not write a copy of the board")
        yield path
    finally:
        # After a timeout KiCad may still be writing here, and Windows then
        # refuses to delete the folder. That must not hide the real error.
        shutil.rmtree(directory, ignore_errors=True)
