"""IPC listings return bare KIID UUIDs, not protobuf text (#599).

An item's ``id`` is a KIID message, so ``str(item.id)`` gives
``'value: "<uuid>"\\n'``. Tracks and vias were switched to ``.id.value`` in
#515; these cover footprints, zones and the selection list.
"""

import sys
from pathlib import Path
from typing import Any, List
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit

# Real kipy objects, so item.id is a KIID message as on a live board.
bt = pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")

from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402

FP_ID = "980f85ff-c9ae-4936-b552-7ae9f1eee865"
ZONE_ID = "55555555-5555-5555-5555-555555555555"


def _footprint(uuid: str) -> Any:
    fp = bt.FootprintInstance()
    fp._proto.id.value = uuid
    fp.reference_field.text.value = "R1"
    return fp


def _zone(uuid: str) -> Any:
    zone = bt.Zone()
    zone._proto.id.value = uuid
    return zone


def _api(monkeypatch, board: Any) -> IPCBoardAPI:
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    return api


def _board(**items: List[Any]) -> Any:
    board = MagicMock()
    board.get_item_bounding_box.return_value = None
    board.get_footprints.return_value = items.get("footprints", [])
    board.get_zones.return_value = items.get("zones", [])
    board.get_selection.return_value = items.get("selection", [])
    return board


def test_list_components_returns_the_bare_uuid(monkeypatch):
    api = _api(monkeypatch, _board(footprints=[_footprint(FP_ID)]))
    (component,) = api.list_components()
    assert component["reference"] == "R1"
    assert component["id"] == FP_ID


def test_get_zones_returns_the_bare_uuid(monkeypatch):
    api = _api(monkeypatch, _board(zones=[_zone(ZONE_ID)]))
    (zone,) = api.get_zones()
    assert zone["id"] == ZONE_ID


def test_get_selection_returns_the_bare_uuid(monkeypatch):
    api = _api(monkeypatch, _board(selection=[_footprint(FP_ID), _zone(ZONE_ID)]))
    assert api.get_selection() == [
        {"type": "FootprintInstance", "id": FP_ID},
        {"type": "Zone", "id": ZONE_ID},
    ]
