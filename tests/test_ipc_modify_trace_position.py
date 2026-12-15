"""modify_trace over IPC finds a trace by position, as the SWIG handler does.

``tool_schemas.py`` declares ``modify_trace`` with ``traceUuid`` or
``position`` ({x, y, unit}) to pick the trace. The SWIG handler takes the
track nearest to ``position`` within 1 mm; the IPC handler answered
"Provide 'traceUuid' to identify the trace", so with KiCad running a
position could not be used at all.

The nearest-track lookup is the one IPCBoardAPI.delete_tracks already used,
now shared by both.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit

bt = pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")
from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.util.units import from_mm  # noqa: E402


def _track(uuid: str, start_mm, end_mm) -> Any:
    track = bt.Track()
    track._proto.id.value = uuid
    track.start = Vector2.from_xy(from_mm(start_mm[0]), from_mm(start_mm[1]))
    track.end = Vector2.from_xy(from_mm(end_mm[0]), from_mm(end_mm[1]))
    return track


def _api(monkeypatch, tracks) -> Any:
    board = MagicMock()
    board.get_tracks.return_value = tracks
    board.get_vias.return_value = []
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    monkeypatch.setattr(IPCBoardAPI, "_notify", lambda self, *a, **k: None, raising=False)
    return api, board


def _two_tracks():
    near = _track("near", (0, 0), (10, 0))
    far = _track("far", (0, 5), (10, 5))
    return near, far


def test_handler_passes_position_through() -> None:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.modify_track.return_value = {"success": True}

    iface._ipc_modify_trace({"position": {"x": 5, "y": 0.2}, "width": 0.3})

    _, kwargs = iface.ipc_board_api.modify_track.call_args
    assert kwargs["uuid"] is None
    assert kwargs["position"] == {"x": 5, "y": 0.2}


@pytest.mark.parametrize(
    "position",
    [
        {"x": 5, "y": 0.4},
        {"x": 5, "y": 0.4, "unit": "mm"},
        {"x": 196.85, "y": 15.75, "unit": "mil"},
    ],
)
def test_modify_track_picks_the_nearest_track(monkeypatch, position) -> None:
    near, far = _two_tracks()
    api, board = _api(monkeypatch, [far, near])

    result = api.modify_track(width=0.3, position=position)

    assert result["success"], result
    assert result["uuid"] == "near"
    assert near.width == from_mm(0.3)
    assert far.width != from_mm(0.3)
    board.update_items.assert_called_once()


@pytest.mark.parametrize(
    "position, message",
    [
        ({"x": 5, "y": 2.5}, "No track found"),  # 2.5 mm from both tracks
        ({"x": 5, "y": 0, "unit": "furlong"}, "Invalid unit"),
    ],
)
def test_modify_track_refuses_a_position_with_no_track_or_a_bad_unit(
    monkeypatch, position, message
) -> None:
    api, board = _api(monkeypatch, list(_two_tracks()))

    result = api.modify_track(width=0.3, position=position)

    assert result["success"] is False
    assert result["message"] == message
    board.update_items.assert_not_called()


def test_modify_track_without_uuid_or_position_is_refused(monkeypatch) -> None:
    api, board = _api(monkeypatch, list(_two_tracks()))

    result = api.modify_track(width=0.3)

    assert result["success"] is False
    board.update_items.assert_not_called()
