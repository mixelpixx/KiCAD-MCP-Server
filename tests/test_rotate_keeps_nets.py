"""rotate_schematic_component keeps every net, or refuses and leaves the file alone.

Turning a wired two-pin part by 180 degrees drags each wire to the other end of
the part. The two wires then lie on top of each other, so the nets on the two
pins became one, and the tool still reported success.

The nets are read back with the server's own list_schematic_nets, so the tests
compare connections and not coordinates.
"""

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))

from commands.wire_connectivity import (  # noqa: E402
    _load_sexp,
    _parse_wires_sexp,
    _to_iu,
)
from commands.wire_dragger import WireDragger  # noqa: E402

pytestmark = pytest.mark.unit

FONT = "(effects (font (size 1.27 1.27)))"
ROOT = "11111111-1111-1111-1111-111111111111"
X = Y = 101.6

# Library pins as {number: (x, y, type)}, with Y up as in a symbol library.
TWO_PIN = {"1": (0, 3.81, "passive"), "2": (0, -3.81, "passive")}
TRANSISTOR = {"1": (-5.08, 0, "input"), "2": (2.54, 5.08, "passive"), "3": (2.54, -5.08, "passive")}
FOUR_PIN = {
    "1": (-7.62, 2.54, "input"),
    "2": (-7.62, -2.54, "input"),
    "3": (7.62, 2.54, "output"),
    "4": (7.62, -2.54, "output"),
}
GROUND = {"1": (0, 0, "power_in")}


def _lib(name: str, pins: Dict[str, Tuple[float, float, str]], power: bool = False) -> str:
    leaf = name.split(":")[-1]
    body = " ".join(
        f'(pin {kind} line (at {x} {y} 0) (length 1.27) (name "~" {FONT}) (number "{num}" {FONT}))'
        for num, (x, y, kind) in pins.items()
    )
    return (
        f'(symbol "{name}" {"(power) " if power else ""}(in_bom yes) (on_board yes)'
        f' (property "Reference" "X" (at 0 0 0) {FONT}) (property "Value" "X" (at 0 0 0) {FONT})'
        f' (symbol "{leaf}_1_1" {body}))'
    )


LIBS = (
    _lib("T:R", TWO_PIN)
    + _lib("T:Q", TRANSISTOR)
    + _lib("T:U", FOUR_PIN)
    + _lib("T:GND", GROUND, power=True)
)


def _part(
    ref: str,
    lib: str = "T:R",
    at: Tuple[float, float] = (X, Y),
    angle: int = 0,
    mirror: Optional[str] = None,
    value: str = "1k",
) -> str:
    return (
        f'(symbol (lib_id "{lib}") (at {at[0]} {at[1]} {angle})'
        f'{f" (mirror {mirror})" if mirror else ""} (unit 1) (in_bom yes) (on_board yes) (dnp no)'
        f' (uuid "{ref}") (property "Reference" "{ref}" (at 0 0 0) {FONT})'
        f' (property "Value" "{value}" (at 0 0 0) {FONT}))'
    )


def _wire(*points: Tuple[float, float]) -> str:
    return "".join(
        f"(wire (pts (xy {a[0]} {a[1]}) (xy {b[0]} {b[1]}))"
        f' (stroke (width 0) (type default)) (uuid "w"))'
        for a, b in zip(points, points[1:])
    )


def _label(name: str, at: Tuple[float, float]) -> str:
    return f'(label "{name}" (at {at[0]} {at[1]} 0) {FONT} (uuid "l-{name}"))'


def _write(tmp_path: Path, *items: str) -> Path:
    path = tmp_path / "sheet.kicad_sch"
    path.write_text(
        f'(kicad_sch (version 20250114) (generator "eeschema") (uuid "{ROOT}") (paper "A4")\n'
        f'(lib_symbols {LIBS})\n{chr(10).join(items)}\n(sheet_instances (path "/" (page "1"))))\n',
        encoding="utf-8",
    )
    return path


def _iface() -> Any:
    from kicad_interface import KiCADInterface

    return KiCADInterface.__new__(KiCADInterface)


def _nets(path: Path) -> Dict[str, List[str]]:
    """{net name: its pins as "R1/1"}, as list_schematic_nets reports them."""
    result = _iface()._handle_list_schematic_nets({"schematicPath": str(path)})
    assert result["success"], result
    return {
        net["name"]: sorted(f"{c['component']}/{c['pin']}" for c in net["connections"])
        for net in result["nets"]
    }


def _rotate(path: Path, reference: str = "R1", **params: Any) -> Dict[str, Any]:
    return _iface()._handle_rotate_schematic_component(
        {"schematicPath": str(path), "reference": reference, **params}
    )


def _pins(
    pins: Dict[str, Tuple[float, float, str]], angle: int, mirror: Optional[str] = None
) -> Dict[str, Tuple[float, float]]:
    """Where the pins of a part at (X, Y) are, and so where its wires start."""
    placed = {}
    for num, (px, py, _kind) in pins.items():
        x, y = WireDragger.pin_world_xy(px, py, X, Y, angle, mirror == "x", mirror == "y")
        placed[num] = (round(x, 4), round(y, 4))
    return placed


def _outward(pin: Tuple[float, float], length: float = 10.16) -> Tuple[float, float]:
    """The point *length* away from *pin*, straight out of the part."""
    dx, dy = pin[0] - X, pin[1] - Y
    if abs(dx) >= abs(dy):
        return round(pin[0] + (length if dx > 0 else -length), 4), pin[1]
    return pin[0], round(pin[1] + (length if dy > 0 else -length), 4)


def _wired_part(
    tmp_path: Path,
    lib: str,
    pins: Dict[str, Tuple[float, float, str]],
    angle: int,
    mirror: Optional[str] = None,
) -> Path:
    """One part with a straight wire on every pin and the label N<pin> at its far end."""
    items = [_part("R1", lib, angle=angle, mirror=mirror)]
    for num, pin in _pins(pins, angle, mirror).items():
        end = _outward(pin)
        items += [_wire(pin, end), _label(f"N{num}", end)]
    return _write(tmp_path, *items)


def _assert_kept_or_refused(path: Path, **params: Any) -> Dict[str, Any]:
    nets, content = _nets(path), path.read_bytes()
    result = _rotate(path, **params)
    if result["success"]:
        assert _nets(path) == nets
    else:
        assert path.read_bytes() == content, "a refused rotation must not touch the file"
        assert "not changed" in result["message"], result
    return result


@pytest.mark.parametrize("mirror", [None, "x", "y"])
@pytest.mark.parametrize("start", [0, 90, 180, 270])
@pytest.mark.parametrize("lib, pins", [("T:R", TWO_PIN), ("T:Q", TRANSISTOR), ("T:U", FOUR_PIN)])
def test_every_turn_keeps_the_nets_or_refuses(tmp_path, lib, pins, start, mirror):
    for turn in (90, 180, 270):
        path = _wired_part(tmp_path, lib, pins, start, mirror)
        assert set(_nets(path)) == {f"N{num}" for num in pins}
        _assert_kept_or_refused(path, angle=(start + turn) % 360)


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("start", [0, 90, 180, 270])
@pytest.mark.parametrize("lib, pins", [("T:R", TWO_PIN), ("T:Q", TRANSISTOR), ("T:U", FOUR_PIN)])
def test_every_mirror_keeps_the_nets_or_refuses(tmp_path, lib, pins, start, axis):
    path = _wired_part(tmp_path, lib, pins, start)
    _assert_kept_or_refused(path, angle=start, mirror=axis)


@pytest.mark.parametrize("start", [0, 90, 180, 270])
def test_quarter_turns_of_a_two_pin_part_still_work(tmp_path, start):
    for turn in (90, 270):
        path = _wired_part(tmp_path, "T:R", TWO_PIN, start)
        assert _assert_kept_or_refused(path, angle=(start + turn) % 360)["success"]


@pytest.mark.parametrize("start", [0, 90, 180, 270])
def test_half_turn_of_a_two_pin_part_names_the_nets_it_would_join(tmp_path, start):
    path = _wired_part(tmp_path, "T:R", TWO_PIN, start)
    result = _assert_kept_or_refused(path, angle=(start + 180) % 360)
    assert result["success"] is False
    assert "N1" in result["message"] and "N2" in result["message"]


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_wires_stay_diagonal_where_squaring_them_up_would_join_nets(tmp_path, turn):
    path = _wired_part(tmp_path, "T:U", FOUR_PIN, 0)
    result = _assert_kept_or_refused(path, angle=turn)
    assert result["success"] is True, result
    assert result["straightenSkipped"] is True
    assert result["wiresStraightened"] == 0


def test_half_turn_with_one_wired_pin_is_refused(tmp_path):
    # The wire of pin 1 would end up running through pin 2. KiCad 10 leaves that
    # pin open, KiCad 11 joins it to the wire.
    path = _write(
        tmp_path,
        _part("R1", angle=90),
        _wire((97.79, Y), (87.63, Y)),
        _label("N1", (87.63, Y)),
    )
    result = _assert_kept_or_refused(path, angle=270)
    assert result["success"] is False
    assert "N1" in result["message"] and "R1/2" in result["message"]


@pytest.mark.parametrize("angle, kept", [(0, True), (180, True), (270, False)])
def test_wires_that_meet_at_the_pin_stay_together(tmp_path, angle, kept):
    path = _write(
        tmp_path,
        _part("R1", angle=90),
        _part("R2", at=(87.63, 88.9)),
        _wire((97.79, Y), (87.63, Y)),
        _wire((97.79, Y), (97.79, 111.76)),
        _wire((87.63, Y), (87.63, 92.71)),
        _label("N1", (97.79, 111.76)),
        _wire((105.41, Y), (115.57, Y)),
        _label("N2", (115.57, Y)),
        f'(junction (at 97.79 {Y}) (diameter 0) (color 0 0 0 0) (uuid "j"))',
    )
    assert _nets(path) == {"N1": ["R1/1", "R2/2"], "N2": ["R1/2"]}
    result = _assert_kept_or_refused(path, angle=angle)
    assert result["success"] is kept


def test_symbol_touching_the_pin_is_kept_with_a_wire(tmp_path):
    # A ground symbol put straight on the pin has no wire to drag.
    path = _write(
        tmp_path,
        _part("R1", angle=90),
        _part("#PWR01", "T:GND", at=(105.41, Y), value="GND"),
        _wire((105.41, Y), (115.57, Y)),
        _label("N2", (115.57, Y)),
        _wire((97.79, Y), (87.63, Y)),
        _label("N1", (87.63, Y)),
    )
    result = _rotate(path, angle=0)
    assert result["success"] is True, result
    assert result["wiresSynthesized"] == 1
    wires = _parse_wires_sexp(_load_sexp(str(path)))
    pin_2 = _to_iu(*_pins(TWO_PIN, 0)["2"])
    assert [_to_iu(105.41, Y), pin_2] in wires
    assert _nets(path) == {"N1": ["R1/1"], "N2": ["R1/2"]}


def test_label_in_the_middle_of_a_wire_is_not_lost(tmp_path):
    path = _write(
        tmp_path,
        _part("R1", angle=90),
        _wire((97.79, Y), (87.63, Y)),
        _label("SDA", (92.71, Y)),
    )
    content = path.read_bytes()
    result = _rotate(path, angle=0)
    assert result["success"] is False
    assert "SDA" in result["message"]
    assert path.read_bytes() == content


def test_part_without_wires_can_be_turned_onto_a_wire(tmp_path):
    # Nothing was connected to R1, so no net is lost by placing it there.
    path = _write(
        tmp_path,
        _part("R1", angle=90),
        _wire((X, 105.41), (115.57, 105.41)),
        _label("N1", (115.57, 105.41)),
    )
    result = _rotate(path, angle=0)
    assert result["success"] is True, result
    assert _nets(path) == {"N1": ["R1/2"]}


def test_wire_is_not_pulled_off_a_sheet_pin(tmp_path):
    path = _write(
        tmp_path,
        _part("R1", angle=90),
        _wire((97.79, Y), (87.63, Y)),
        f'(sheet (at 77.47 88.9) (size 10.16 25.4) (uuid "s")'
        f' (property "Sheetname" "sub" (at 0 0 0) {FONT})'
        f' (property "Sheetfile" "sub.kicad_sch" (at 0 0 0) {FONT})'
        f' (pin "IN" input (at 87.63 {Y} 0) (uuid "p") {FONT}))',
    )
    result = _rotate(path, angle=0)
    assert result["success"] is True, result
    ends = {end for wire in _parse_wires_sexp(_load_sexp(str(path))) for end in wire}
    assert ends == {_to_iu(87.63, Y), _to_iu(*_pins(TWO_PIN, 0)["1"])}


def test_symbol_with_its_own_library_copy_does_not_lose_its_wires(tmp_path):
    # KiCad stores a symbol edited in the schematic under lib_name. The drag looks
    # for lib_id only, finds no pins there and would leave every wire behind.
    part = _part("R1", "Gone:R", angle=90).replace('(lib_id "', '(lib_name "T:R") (lib_id "')
    path = _write(
        tmp_path,
        part,
        _wire((97.79, Y), (87.63, Y)),
        _label("N1", (87.63, Y)),
    )
    content = path.read_bytes()
    result = _rotate(path, angle=0)
    assert result["success"] is False
    assert "N1" in result["message"]
    assert path.read_bytes() == content


def test_unrelated_open_tee_on_the_sheet_does_not_block_a_rotation(tmp_path):
    # sync_junctions dots a T that was drawn without a junction. That is a
    # repair of its own and no reason to refuse the rotation.
    path = _write(
        tmp_path,
        _part("R1", angle=90),
        _wire((97.79, Y), (87.63, Y)),
        _label("N1", (87.63, Y)),
        _wire((50.8, 50.8), (71.12, 50.8)),
        _label("A", (50.8, 50.8)),
        _wire((60.96, 50.8), (60.96, 60.96)),
        _label("B", (60.96, 60.96)),
    )
    assert _rotate(path, angle=0)["success"] is True
