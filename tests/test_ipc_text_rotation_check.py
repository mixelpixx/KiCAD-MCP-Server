"""How the rotation of a new board label is read back from KiCad (#704)."""

import pytest
from kicad_api.ipc_backend import _check_text_rotation

pytestmark = pytest.mark.unit
UID = "11111111-1111-1111-1111-111111111111"


def _board(monkeypatch, at):
    text = (
        '(kicad_pcb\n\t(gr_text "see (gr_text here"\n\t\t(at 1 2 45)\n\t\t(uuid "other")\n\t)\n'
        f'\t(gr_text "new"\n\t\t(at {at})\n\t\t(uuid "{UID}")\n\t)\n)\n'
    )
    monkeypatch.setattr("utils.ipc_snapshot.board_as_string", lambda board: text)


@pytest.mark.parametrize(
    "at,rotation",
    [("1 2 33.33333333", 33.3333333333333), ("1 2 -90", 270), ("1 2", 360), ("1 2 0.1", 0.1)],
)
def test_the_saved_angle_is_accepted(monkeypatch, at, rotation):
    _board(monkeypatch, at)
    _check_text_rotation(None, UID, rotation)


@pytest.mark.parametrize("at", ["1 2", "1 2 0", "1 2 30.001"])
def test_a_lost_or_different_angle_is_refused(monkeypatch, at):
    _board(monkeypatch, at)
    with pytest.raises(ValueError, match="serialized text rotation"):
        _check_text_rotation(None, UID, 30)


def test_a_missing_label_is_reported(monkeypatch):
    _board(monkeypatch, "1 2 30")
    with pytest.raises(RuntimeError, match="Cannot verify"):
        _check_text_rotation(None, "absent", 30)
