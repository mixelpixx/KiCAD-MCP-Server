"""Compare the nets of one schematic sheet before and after an edit.

Tools that drag wires along with a symbol move coordinates, and a wire that ends
up on top of another wire or pin joins two nets without any error. A snapshot
taken before the edit and one taken after it show whether that happened.

Works on the in-memory sexpdata list, one sheet at a time. Nothing is read from
or written to disk.
"""

from collections import defaultdict
from typing import Any, Dict, FrozenSet, Hashable, List, NamedTuple, Optional, Set, Tuple

from commands.wire_dragger import WireDragger
from sexpdata import Symbol

_IU_PER_MM = 10000  # KiCad schematic internal units per millimeter
_LABEL_KINDS = ("label", "global_label", "hierarchical_label")
_MAX_LISTED_PINS = 3

Point = Tuple[int, int]


class Terminal(NamedTuple):
    """Something a net connects: a pin, a label, a sheet pin or a bus entry end.

    ``key`` stays the same while the item moves. ``names_net`` marks the ones
    whose ``text`` is the name of the net (labels and power symbols).
    """

    key: Hashable
    point: Point
    text: str
    names_net: bool = False
    symbol: Optional[int] = None


class NetSnapshot(NamedTuple):
    """Which terminals are connected, in two readings of a pin in mid-wire.

    KiCad 10 joins a pin to a wire only where the wire ends or a junction sits,
    KiCad 11 also where the wire runs through the pin. ``certain`` holds the
    connections both versions make, ``possible`` adds the ones of KiCad 11.
    Both map a terminal key to a net id that is only valid in this snapshot.
    """

    terminals: Dict[Hashable, Terminal]
    certain: Dict[Hashable, Hashable]
    possible: Dict[Hashable, Hashable]
    wired: FrozenSet[Hashable]


class _Groups:
    """Union-find over hashable nodes."""

    def __init__(self) -> None:
        self._parent: Dict[Hashable, Hashable] = {}

    def find(self, node: Hashable) -> Hashable:
        parent = self._parent
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    def join(self, a: Hashable, b: Hashable) -> None:
        self._parent[self.find(a)] = self.find(b)


class _Wires:
    """Wire segments, indexed so that the ones through a point are found quickly."""

    def __init__(self, sch_data: list) -> None:
        self.segments: List[Tuple[Point, Point]] = []
        self._by_row: Dict[int, List[int]] = defaultdict(list)
        self._by_column: Dict[int, List[int]] = defaultdict(list)
        self._diagonal: List[int] = []
        for item in _items(sch_data, "wire"):
            points = [_iu(p[1], p[2]) for p in _items(_child(item, "pts") or [], "xy")]
            for a, b in zip(points, points[1:]):
                self._add(a, b)

    def _add(self, a: Point, b: Point) -> None:
        index = len(self.segments)
        self.segments.append((a, b))
        if a[1] == b[1]:
            self._by_row[a[1]].append(index)
        elif a[0] == b[0]:
            self._by_column[a[0]].append(index)
        else:
            self._diagonal.append(index)

    def through(self, p: Point) -> List[int]:
        """Indices of the segments *p* lies on, ends included."""
        candidates = self._by_row.get(p[1], []) + self._by_column.get(p[0], []) + self._diagonal
        return [i for i in candidates if _on_segment(p, *self.segments[i])]


def _iu(x: Any, y: Any) -> Point:
    return round(float(x) * _IU_PER_MM), round(float(y) * _IU_PER_MM)


def _items(node: list, tag: str) -> List[list]:
    """The direct children of *node* that start with *tag*."""
    symbol = Symbol(tag)
    return [item for item in node if isinstance(item, list) and item and item[0] == symbol]


def _child(node: list, tag: str) -> Optional[list]:
    found = _items(node, tag)
    return found[0] if found else None


def _on_segment(p: Point, a: Point, b: Point) -> bool:
    if (b[0] - a[0]) * (p[1] - a[1]) != (b[1] - a[1]) * (p[0] - a[0]):
        return False
    return min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])


def _property(symbol: list, name: str) -> str:
    for prop in _items(symbol, "property"):
        if len(prop) >= 3 and str(prop[1]) == name:
            return str(prop[2])
    return ""


def _pin_terminals(sch_data: list) -> List[Terminal]:
    """Every pin of every placed symbol, at its position on the sheet."""
    from commands.pin_locator import PinLocator

    library = {str(d[1]): d for d in _items(_child(sch_data, "lib_symbols") or [], "symbol")}
    pin_defs = {name: PinLocator.parse_symbol_definition(d) for name, d in library.items()}
    power = {name for name, d in library.items() if _child(d, "power")}

    terminals = []
    for symbol in _items(sch_data, "symbol"):
        # A symbol edited in this schematic names its own library copy in lib_name.
        name_node = _child(symbol, "lib_name") or _child(symbol, "lib_id")
        at = _child(symbol, "at")
        if name_node is None or at is None:
            continue
        name = str(name_node[1])
        unit = WireDragger._symbol_unit(symbol)
        reference = _property(symbol, "Reference").rstrip("_")
        mirror = {str(m[1]) for m in _items(symbol, "mirror")}
        angle = float(at[3]) if len(at) > 3 else 0.0
        for number, pin in pin_defs.get(name, {}).items():
            if unit is not None and pin.get("unit") not in (0, None, unit):
                continue
            x, y = WireDragger.pin_world_xy(
                pin["x"], pin["y"], float(at[1]), float(at[2]), angle, "x" in mirror, "y" in mirror
            )
            # PWR_FLAG is a power symbol too, but its pin is an output and
            # does not name the net.
            names_net = name in power and pin.get("type") == "power_in"
            text = _property(symbol, "Value") if names_net else f"{reference}/{number}"
            terminals.append(Terminal((id(symbol), number), _iu(x, y), text, names_net, id(symbol)))
    return terminals


def _other_terminals(sch_data: list) -> Tuple[List[Terminal], List[Terminal]]:
    """(labels, sheet pins and bus entry ends)."""
    labels = []
    for kind in _LABEL_KINDS:
        for item in _items(sch_data, kind):
            at = _child(item, "at")
            if at is not None:
                labels.append(Terminal(id(item), _iu(at[1], at[2]), str(item[1]), True))

    ends = []
    for sheet in _items(sch_data, "sheet"):
        for pin in _items(sheet, "pin"):
            at = _child(pin, "at")
            if at is not None:
                ends.append(Terminal(id(pin), _iu(at[1], at[2]), f"sheet pin {pin[1]}"))
    for entry in _items(sch_data, "bus_entry"):
        at, size = _child(entry, "at"), _child(entry, "size")
        if at is not None and size is not None:
            x, y, dx, dy = (float(v) for v in (*at[1:3], *size[1:3]))
            ends.append(Terminal((id(entry), 0), _iu(x, y), "bus entry"))
            ends.append(Terminal((id(entry), 1), _iu(x + dx, y + dy), "bus entry"))
    return labels, ends


def snapshot_nets(sch_data: list) -> NetSnapshot:
    """Read which pins, labels, sheet pins and bus entries of a sheet are connected.

    Terminals are keyed by object identity, so two snapshots can be compared
    only when the list was edited in place between them.
    """
    wires = _Wires(sch_data)
    labels, ends = _other_terminals(sch_data)
    terminals = _pin_terminals(sch_data) + labels + ends
    groups = _Groups()

    def join_wires_through(p: Point) -> None:
        for i in wires.through(p):
            groups.join(p, ("wire", i))

    # A wire that ends on the middle of another one counts as connected, as in
    # wire_connectivity: sync_junctions puts the missing junction there.
    for a, b in wires.segments:
        join_wires_through(a)
        join_wires_through(b)
    for junction in _items(sch_data, "junction"):
        at = _child(junction, "at")
        if at is not None:
            join_wires_through(_iu(at[1], at[2]))
    for label in labels:
        join_wires_through(label.point)
    for t in terminals:
        groups.join(t.key, t.point)
        if t.names_net:
            groups.join(t.point, ("name", t.text))
    certain = {t.key: groups.find(t.key) for t in terminals}

    for t in terminals:
        join_wires_through(t.point)
    possible = {t.key: groups.find(t.key) for t in terminals}
    wired = frozenset(t.key for t in terminals if wires.through(t.point))
    return NetSnapshot({t.key: t for t in terminals}, certain, possible, wired)


def _members(nets: Dict[Hashable, Hashable]) -> Dict[Hashable, List[Hashable]]:
    members: Dict[Hashable, List[Hashable]] = defaultdict(list)
    for key, net in nets.items():
        members[net].append(key)
    return members


def _describe(snapshot: NetSnapshot, keys: List[Hashable]) -> str:
    """The name of the net with these terminals, or some of its pins."""
    terminals = [snapshot.terminals[key] for key in keys]
    names = sorted({t.text for t in terminals if t.names_net})
    if names:
        return "net " + "/".join(names)
    pins = sorted({t.text for t in terminals})
    more = ", ..." if len(pins) > _MAX_LISTED_PINS else ""
    return f"the unnamed net of {', '.join(pins[:_MAX_LISTED_PINS])}{more}"


def _joined_nets(before: NetSnapshot, after: NetSnapshot, symbol: list) -> List[List[str]]:
    """Groups of nets that were separate before and are one net after."""
    members = _members(before.possible)

    def is_open_pin(net: Hashable) -> bool:
        """A net that is nothing but unconnected pins of the edited symbol."""
        return all(
            key not in before.wired and before.terminals[key].symbol == id(symbol)
            for key in members[net]
        )

    def touches_symbol(net: Hashable) -> bool:
        return any(before.terminals[key].symbol == id(symbol) for key in members[net])

    joined = []
    for keys in _members(after.possible).values():
        nets: Set[Hashable] = {before.possible[key] for key in keys if key in before.possible}
        connected = [net for net in nets if not is_open_pin(net)]
        # An open pin that lands on a net is how parts are placed on a wire. It
        # is a short only when another pin of the same part is on that net.
        shorted_part = len(nets) > len(connected) and any(map(touches_symbol, connected))
        if len(connected) > 1 or shorted_part:
            joined.append(sorted(_describe(before, members[net]) for net in nets))
    return joined


def _split_nets(before: NetSnapshot, after: NetSnapshot) -> List[str]:
    """Nets whose terminals are no longer all connected to each other."""
    return [
        _describe(before, keys)
        for keys in _members(before.certain).values()
        if len({after.certain.get(key) for key in keys}) > 1
    ]


def describe_net_changes(before: NetSnapshot, after: NetSnapshot, symbol: list) -> List[str]:
    """Say which nets an edit of *symbol* joined or split; empty when none.

    *symbol* is the placed symbol that was moved or rotated. Its unconnected pins
    may gain a connection, every other connection has to stay as it was.
    """
    joined = [f"join {' and '.join(nets)}" for nets in _joined_nets(before, after, symbol)]
    split = [f"disconnect part of {net}" for net in _split_nets(before, after)]
    return sorted(joined) + sorted(split)
