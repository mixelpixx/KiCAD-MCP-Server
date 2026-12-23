"""Zooming the open Schematic Editor to the place of an edit."""

import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from utils.schematic_focus import changed_part, show_part  # noqa: E402

from utils import schematic_focus  # noqa: E402


def _symbol(ref, x, y, value="1k"):
    return (
        f'\t(symbol\n\t\t(lib_id "D:R")\n\t\t(at {x} {y} 0)\n'
        f'\t\t(property "Reference" "{ref}"\n\t\t\t(at {x} {y} 0)\n\t\t)\n'
        f'\t\t(property "Value" "{value}"\n\t\t\t(at {x} {y} 0)\n\t\t)\n\t)\n'
    )


def _wire(x1, y1, x2, y2):
    return f"\t(wire\n\t\t(pts\n\t\t\t(xy {x1} {y1}) (xy {x2} {y2})\n\t\t)\n\t)\n"


def _sch(*items):
    return "(kicad_sch\n\t(version 20260306)\n" + "".join(items) + ")\n"


R1, R2, PWR = _symbol("R1", 50, 50), _symbol("R2", 150, 50), _symbol("#PWR01", 151, 60)


def test_edited_part():
    assert changed_part(_sch(R1, R2), _sch(R1, _symbol("R2", 150, 50, "2k"))) == "R2"


def test_added_part():
    assert changed_part(_sch(R1), _sch(R1, R2)) == "R2"


@pytest.mark.parametrize("flip", [False, True])
def test_wire_shows_the_nearest_part_but_not_a_power_symbol(flip):
    pair = _sch(R1, R2, PWR), _sch(R1, R2, PWR, _wire(150, 60, 160, 60))
    assert changed_part(*(reversed(pair) if flip else pair)) == "R2"


def test_deleted_part_shows_its_neighbour():
    assert changed_part(_sch(R1, R2, _symbol("R3", 140, 50)), _sch(R1, R2)) == "R2"


def test_nothing_changed():
    assert changed_part(_sch(R1), _sch(R1)) is None


def test_message_sent_to_the_editor():
    with socket.create_server(("127.0.0.1", 0)) as server:
        got = []

        def serve():
            conn, _ = server.accept()
            with conn:
                got.append(conn.recv(100))

        thread = threading.Thread(target=serve)
        thread.start()
        assert show_part("R1", port=server.getsockname()[1])
        thread.join(5)
    assert got == [b'$PART: "R1"']


def test_no_editor_or_odd_reference():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert not show_part('R1" $NET: "GND', port=port)
    assert not show_part("R1", port=port)


def test_board_is_asked_when_no_schematic_editor_listens(monkeypatch):
    asked = []
    monkeypatch.setattr(schematic_focus, "_show_in_schematic", lambda ref, port: False)
    monkeypatch.setattr(schematic_focus, "_show_on_board", lambda *a: asked.append(a) or True)
    assert show_part("R1", "proj")
    assert not show_part("R1")
    assert asked == [("R1", "proj")]
