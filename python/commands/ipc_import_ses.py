"""Import a Specctra session (.ses) into the live board over IPC, without pcbnew.

KiCad has no SES import in ``kicad-cli`` or in the IPC API, so the server reads the
session itself and applies it in one commit, so a single undo reverts the import.

What it does follows ``DSN::SPECCTRA_DB::FromSESSION`` in KiCad 10
(``pcbnew/specctra_import_export/specctra_import.cpp``):

- every unlocked track, arc and via is removed; locked ones stay;
- each ``path`` wire becomes one track per pair of consecutive points, each ``qarc``
  an arc; ``polygon`` wires are ignored (the board keeps its own zones);
- each via vertex becomes a via whose drill comes from the padstack name
  (``Via[0-1]_800:400_um``), falling back to the Default net class;
- ``(type fix)`` wires and vias are locked;
- a net missing from the board leaves the item unconnected (net 0);
- ``placement`` moves and rotates the parts it names;
- one unresolvable item (unknown layer, padstack or reference) is skipped and counted
  instead of aborting the whole session.

Where this differs, on purpose:

- **Via types.** KiCad 10 labels a non-through via BURIED whenever it spans more
  than the outer layer, and its MICROVIA branch can never match. Here a via that spans
  every copper layer is THROUGH, one that touches one outer layer is BLIND (MICRO when
  it spans just an outer layer and its neighbour), and one that touches neither is
  BURIED.
- **Drills** are always set explicitly. KiCad 10 leaves a drill equal to the Default
  class's as "undefined", which the SWIG path then restores (see ``_restore_via_drills``).
- **Placement** is applied only to parts whose position or rotation actually changes,
  because updating a footprint over IPC rewrites it (#569). A part the session puts on
  the other side is reported, not flipped.
- DRC markers are left alone; the next DRC replaces them.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# S-expression reading
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))')
# The parser section can declare the quote character itself, e.g. (string_quote "),
# which a tokenizer would read as the start of a string.
_STRING_QUOTE_RE = re.compile(r"\(\s*string_quote\s+\S\s*\)")


class SessionError(ValueError):
    """The file is not a readable Specctra session."""


def parse_sexpr(text: str) -> list:
    """Parse one top-level s-expression into nested lists of strings.

    Quoted strings lose their quotes. Specctra lets a file declare another quote
    character with ``(string_quote ...)``; Freerouting and KiCad both use ``"``,
    which is the only one handled here.
    """
    text = _STRING_QUOTE_RE.sub("", text)
    stack: List[list] = [[]]
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip() == "":
                break
            raise SessionError(f"unreadable text at offset {pos}")
        pos = m.end()
        opened, closed, quoted, atom = m.groups()
        if opened:
            stack.append([])
        elif closed:
            if len(stack) == 1:
                raise SessionError(f"unbalanced ')' at offset {pos - 1}")
            done = stack.pop()
            stack[-1].append(done)
        elif quoted is not None:
            stack[-1].append(quoted)
        elif atom is not None:
            stack[-1].append(atom)
    if len(stack) != 1:
        raise SessionError("the session file ends inside an open '('")
    top = [item for item in stack[0] if isinstance(item, list)]
    if not top:
        raise SessionError("no s-expression found")
    return top[0]


def _children(node: list, key: str) -> List[list]:
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == key]


def _child(node: Optional[list], key: str) -> Optional[list]:
    if node is None:
        return None
    found = _children(node, key)
    return found[0] if found else None


def _atoms(node: list) -> List[str]:
    return [c for c in node[1:] if isinstance(c, str)]


# ---------------------------------------------------------------------------
# The session, as data
# ---------------------------------------------------------------------------

_NM_PER_UNIT = {"inch": 25.4e6, "mil": 25.4e3, "cm": 1e7, "mm": 1e6, "um": 1e3}


@dataclass(frozen=True)
class Resolution:
    unit: str = "inch"
    value: float = 1.0

    def scale(self, distance: float) -> int:
        """Session distance to nm, as KiCad's ``scale()`` (unknown units are inches)."""
        factor = _NM_PER_UNIT.get(self.unit, _NM_PER_UNIT["inch"])
        return _kiround(factor * distance / self.value)

    def point(self, x: float, y: float) -> Tuple[int, int]:
        """Session point to KiCad nm, with y negated (``mapPt``)."""
        return self.scale(x), -self.scale(y)


def _kiround(v: float) -> int:
    """KiROUND: round half away from zero."""
    return int(math.floor(v + 0.5)) if v >= 0 else -int(math.floor(-v + 0.5))


def _resolution(node: Optional[list], inherited: Resolution) -> Resolution:
    res = _child(node, "resolution")
    if res is None:
        return inherited
    atoms = _atoms(res)
    if len(atoms) < 2:
        raise SessionError("resolution needs a unit and a value")
    try:
        return Resolution(atoms[0].lower(), float(atoms[1]))
    except ValueError as exc:
        raise SessionError(f"bad resolution {atoms!r}") from exc


@dataclass
class Place:
    reference: str
    x: int
    y: int
    side: str
    rotation: float


@dataclass
class Wire:
    kind: str  # "path", "qarc" or another shape name (ignored)
    layer: str
    width: int
    points: List[Tuple[int, int]]
    fixed: bool


@dataclass
class ViaRef:
    padstack: str
    points: List[Tuple[int, int]]
    fixed: bool


@dataclass
class NetOut:
    name: str
    wires: List[Wire] = field(default_factory=list)
    vias: List[ViaRef] = field(default_factory=list)


@dataclass
class Padstack:
    name: str
    shapes: List[Tuple[str, str, int]]  # (shape type, layer name, diameter nm)


@dataclass
class Session:
    places: List[Place]
    padstacks: Dict[str, Padstack]
    nets: List[NetOut]
    has_placement: bool


def _is_fixed(node: list) -> bool:
    t = _child(node, "type")
    return bool(t and _atoms(t) and _atoms(t)[0] == "fix")


def _numbers(atoms: Sequence[str]) -> List[float]:
    out = []
    for a in atoms:
        try:
            out.append(float(a))
        except ValueError:
            break
    return out


def read_session(text: str) -> Session:
    """Read a session into plain data, in KiCad nm and KiCad's y direction."""
    root = parse_sexpr(text)
    if not root or root[0] != "session":
        raise SessionError('Session file is missing the "session" section')
    routes = _child(root, "routes")
    if routes is None:
        raise SessionError('Session file is missing the "routes" section')
    library = _child(routes, "library_out")
    if library is None:
        raise SessionError('Session file is missing the "library_out" section')

    base = _resolution(root, Resolution())

    places: List[Place] = []
    placement = _child(root, "placement")
    if placement is not None:
        p_res = _resolution(placement, base)
        for component in _children(placement, "component"):
            for place in _children(component, "place"):
                atoms = _atoms(place)
                if not atoms:
                    continue
                nums = _numbers(atoms[1:3])
                if len(nums) < 2:  # no vertex: KiCad leaves the part alone
                    continue
                side = atoms[3] if len(atoms) > 3 else "front"
                rotation = float(atoms[4]) if len(atoms) > 4 else 0.0
                x, y = p_res.point(nums[0], nums[1])
                places.append(Place(atoms[0], x, y, side, rotation))

    r_res = _resolution(routes, base)

    padstacks: Dict[str, Padstack] = {}
    for ps in _children(library, "padstack"):
        atoms = _atoms(ps)
        if not atoms:
            continue
        shapes = []
        for shape in _children(ps, "shape"):
            inner = next((c for c in shape[1:] if isinstance(c, list)), None)
            if inner is None:
                continue
            kind = inner[0]
            a = _atoms(inner)
            layer = a[0] if a else ""
            diameter = r_res.scale(float(a[1])) if kind == "circle" and len(a) > 1 else 0
            shapes.append((kind, layer, diameter))
        padstacks[atoms[0]] = Padstack(atoms[0], shapes)

    nets: List[NetOut] = []
    network = _child(routes, "network_out")
    for net in _children(network, "net") if network is not None else []:
        atoms = _atoms(net)
        out = NetOut(atoms[0] if atoms else "")
        for wire in _children(net, "wire"):
            shape = next((c for c in wire[1:] if isinstance(c, list) and c[0] != "type"), None)
            if shape is None:
                continue
            a = _atoms(shape)
            if shape[0] in ("path", "qarc") and len(a) >= 2:
                nums = _numbers(a[2:])
                pts = [r_res.point(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
                out.wires.append(
                    Wire(shape[0], a[0], r_res.scale(float(a[1])), pts, _is_fixed(wire))
                )
            else:
                out.wires.append(Wire(shape[0], a[0] if a else "", 0, [], _is_fixed(wire)))
        for via in _children(net, "via"):
            a = _atoms(via)
            if not a:
                continue
            nums = _numbers(a[1:])
            pts = [r_res.point(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
            out.vias.append(ViaRef(a[0], pts, _is_fixed(via)))
        nets.append(out)

    return Session(places, padstacks, nets, placement is not None)


# ---------------------------------------------------------------------------
# Geometry helpers, as KiCad's trigo.cpp
# ---------------------------------------------------------------------------


def _rotate(px: int, py: int, cx: int, cy: int, angle_deg: float) -> Tuple[int, int]:
    """KiCad's RotatePoint about a centre (y down; positive angles turn x toward -y)."""
    a = math.fmod(angle_deg, 360.0)
    if a < 0:
        a += 360.0
    x, y = px - cx, py - cy
    if a == 0:
        rx, ry = x, y
    elif a == 90:
        rx, ry = y, -x
    elif a == 180:
        rx, ry = -x, -y
    elif a == 270:
        rx, ry = -y, x
    else:
        r = math.radians(a)
        s, c = math.sin(r), math.cos(r)
        rx, ry = _kiround(y * s + x * c), _kiround(y * c - x * s)
    return rx + cx, ry + cy


def arc_mid(
    start: Tuple[int, int], end: Tuple[int, int], center: Tuple[int, int]
) -> Tuple[int, int]:
    """KiCad's CalcArcMid(start, end, center, minArcAngle=true)."""
    sa = math.degrees(math.atan2(start[1] - center[1], start[0] - center[0]))
    ea = math.degrees(math.atan2(end[1] - center[1], end[0] - center[0]))
    d = math.fmod(sa - ea, 360.0)
    if d <= -180:
        d += 360
    elif d > 180:
        d -= 360
    return _rotate(start[0], start[1], center[0], center[1], d / 2)


def padstack_drill_nm(name: str) -> Optional[int]:
    """Drill from a KiCad-exported padstack name: after ':' and before the last '_' (um)."""
    colon = name.find(":")
    under = name.rfind("_")
    if colon < 0 or under < 0 or under <= colon:
        return None
    m = re.match(r"\s*([-+]?\d+(?:\.\d*)?|[-+]?\.\d+)", name[colon + 1 : under])
    if not m:
        return None
    return int(float(m.group(1)) * 1000.0)


# ---------------------------------------------------------------------------
# The plan: what will change, computed without touching the board
# ---------------------------------------------------------------------------


@dataclass
class PlannedTrack:
    start: Tuple[int, int]
    end: Tuple[int, int]
    layer: int  # index into the board's copper stack, 0 = top
    width: int
    net: str  # "" = unconnected
    locked: bool
    mid: Optional[Tuple[int, int]] = None  # set for arcs


@dataclass
class PlannedVia:
    position: Tuple[int, int]
    diameter: int
    drill: int
    kind: str  # through, blind, buried, micro
    top: int  # copper stack indices, top <= bottom
    bottom: int
    net: str
    locked: bool


@dataclass
class PlannedMove:
    reference: str
    position: Tuple[int, int]
    orientation: float


@dataclass
class Plan:
    tracks: List[PlannedTrack] = field(default_factory=list)
    vias: List[PlannedVia] = field(default_factory=list)
    moves: List[PlannedMove] = field(default_factory=list)
    side_changes: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    unknown_nets: List[str] = field(default_factory=list)
    ignored_shapes: int = 0


@dataclass
class BoardFacts:
    """What the plan needs to know about the live board."""

    copper_names: List[str]  # user-visible names, top to bottom
    net_names: Iterable[str]
    default_via_drill: Optional[int]
    # reference -> list of (x, y, orientation degrees, side "front"/"back")
    footprints: Dict[str, List[Tuple[int, int, float, str]]]


def _via_kind(top: int, bottom: int, count: int) -> str:
    if top == 0 and bottom == count - 1:
        return "through"
    outer_top, outer_bottom = top == 0, bottom == count - 1
    if outer_top or outer_bottom:
        return "micro" if bottom - top == 1 else "blind"
    return "buried"


def _norm_angle(a: float) -> float:
    a = math.fmod(a, 360.0)
    return a + 360.0 if a < 0 else a


def plan_import(session: Session, facts: BoardFacts) -> Plan:
    plan = Plan()
    layers = {name: i for i, name in enumerate(facts.copper_names)}
    count = len(facts.copper_names)
    nets = set(facts.net_names)

    for place in session.places:
        found = facts.footprints.get(place.reference, [])
        if len(found) != 1:
            plan.skipped.append(
                f"placement {place.reference}: "
                + ("not on the board" if not found else "reference is not unique")
            )
            continue
        x, y, orientation, side = found[0]
        want = _norm_angle(place.rotation + (180.0 if place.side == "back" else 0.0))
        if place.side != side:
            plan.side_changes.append(place.reference)
            continue
        if (x, y) != (place.x, place.y) or abs(_norm_angle(orientation) - want) > 1e-6:
            plan.moves.append(PlannedMove(place.reference, (place.x, place.y), want))

    for net in session.nets:
        net_name = net.name if net.name in nets else ""
        if net.name and not net_name and (net.wires or net.vias):
            plan.unknown_nets.append(net.name)
        for wire in net.wires:
            if wire.kind not in ("path", "qarc"):
                plan.ignored_shapes += 1
                continue
            if wire.layer not in layers:
                plan.skipped.append(f"wire on net {net.name!r}: unknown layer {wire.layer!r}")
                continue
            layer = layers[wire.layer]
            if wire.kind == "path":
                for a, b in zip(wire.points, wire.points[1:]):
                    plan.tracks.append(PlannedTrack(a, b, layer, wire.width, net_name, wire.fixed))
            elif len(wire.points) >= 3:
                start, end, center = wire.points[0], wire.points[1], wire.points[2]
                plan.tracks.append(
                    PlannedTrack(
                        start,
                        end,
                        layer,
                        wire.width,
                        net_name,
                        wire.fixed,
                        arc_mid(start, end, center),
                    )
                )
            else:
                plan.skipped.append(f"arc on net {net.name!r}: fewer than three points")
        for via in net.vias:
            ps = session.padstacks.get(via.padstack)
            if ps is None:
                plan.skipped.append(f"via on net {net.name!r}: missing padstack {via.padstack!r}")
                continue
            planned = _plan_via(ps, via, net_name, layers, count, facts.default_via_drill)
            if isinstance(planned, str):
                plan.skipped.append(f"via on net {net.name!r}: {planned}")
                continue
            plan.vias.extend(planned)
    return plan


def _plan_via(ps, via, net_name, layers, count, default_drill):
    if not ps.shapes:
        return "padstack has no shapes"
    if any(kind != "circle" for kind, _, _ in ps.shapes):
        return f"unsupported via shape in {ps.name!r}"
    diameter = ps.shapes[0][2]
    if len(ps.shapes) in (1, count):
        top, bottom = 0, count - 1
    else:
        idx = []
        for _, layer, _ in ps.shapes:
            if layer not in layers:
                return f"unknown layer {layer!r}"
            idx.append(layers[layer])
        top, bottom = min(idx), max(idx)
    drill = padstack_drill_nm(ps.name)
    if drill is None:
        drill = default_drill
    if not drill:
        return f"no drill in padstack {ps.name!r} and no Default via drill"
    kind = _via_kind(top, bottom, count)
    return [
        PlannedVia(p, diameter, drill, kind, top, bottom, net_name, via.fixed) for p in via.points
    ]


# ---------------------------------------------------------------------------
# Applying the plan over IPC
# ---------------------------------------------------------------------------


class ImportUncertain(RuntimeError):
    """The commit may or may not have landed; the caller must inspect KiCad."""


def board_facts(board) -> Tuple[BoardFacts, list]:
    """Read the board facts the plan needs, plus the copper layer ids in stack order."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    enabled = set(board.get_enabled_layers())
    count = board.get_copper_layer_count()
    stack = [BoardLayer.BL_F_Cu] + [
        getattr(BoardLayer, f"BL_In{i}_Cu") for i in range(1, max(count - 1, 0))
    ]
    if count > 1:
        stack.append(BoardLayer.BL_B_Cu)
    stack = [layer for layer in stack if layer in enabled]
    names = [board.get_layer_name(layer) for layer in stack]

    default_drill = None
    try:
        for nc in board.get_project().get_net_classes():
            if nc.name == "Default":
                default_drill = nc.via_drill
                break
    except Exception:
        default_drill = None

    footprints: Dict[str, List[Tuple[int, int, float, str]]] = {}
    for fp in board.get_footprints():
        side = "back" if fp.layer == BoardLayer.BL_B_Cu else "front"
        footprints.setdefault(fp.reference_field.text.value, []).append(
            (fp.position.x, fp.position.y, fp.orientation.degrees, side)
        )
    facts = BoardFacts(names, [n.name for n in board.get_nets()], default_drill, footprints)
    return facts, stack


def _build_items(board, plan: Plan, stack: list):
    from kipy.board_types import ArcTrack, Track, Via
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import ViaType

    nets = {n.name: n for n in board.get_nets()}
    kinds = {
        "through": ViaType.VT_THROUGH,
        "blind": ViaType.VT_BLIND,
        "buried": ViaType.VT_BURIED,
        "micro": ViaType.VT_MICRO,
    }
    items = []
    for t in plan.tracks:
        item = ArcTrack() if t.mid is not None else Track()
        item.start = Vector2.from_xy(*t.start)
        item.end = Vector2.from_xy(*t.end)
        if t.mid is not None:
            item.mid = Vector2.from_xy(*t.mid)
        item.width = t.width
        item.layer = stack[t.layer]
        if t.net:
            item.net = nets[t.net]
        item.locked = t.locked
        items.append(item)
    for v in plan.vias:
        via = Via()
        via.position = Vector2.from_xy(*v.position)
        via.type = kinds[v.kind]
        via.padstack.drill.start_layer = stack[v.top]
        via.padstack.drill.end_layer = stack[v.bottom]
        via.diameter = v.diameter
        via.drill_diameter = v.drill
        if v.net:
            via.net = nets[v.net]
        via.locked = v.locked
        items.append(via)
    return items


def apply_plan(board, plan: Plan, stack: list, description: str) -> Dict[str, Any]:
    """Remove unlocked routing, create the planned items and move parts, in one commit."""
    from kipy.geometry import Angle, Vector2

    old = [t for t in list(board.get_tracks()) + list(board.get_vias()) if not t.locked]
    kept = len(board.get_tracks()) + len(board.get_vias()) - len(old)
    items = _build_items(board, plan, stack)
    moved: List[str] = []

    commit = board.begin_commit()
    try:
        if old:
            board.remove_items(old)
        created = board.create_items(items) if items else []
        if len(created) != len(items):
            raise RuntimeError(f"KiCad created {len(created)} of {len(items)} items")
        if plan.moves:
            by_ref = {fp.reference_field.text.value: fp for fp in board.get_footprints()}
            changed = []
            for move in plan.moves:
                fp = by_ref[move.reference]
                fp.position = Vector2.from_xy(*move.position)
                fp.orientation = Angle.from_degrees(move.orientation)
                changed.append(fp)
                moved.append(move.reference)
            board.update_items(changed)
    except Exception:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            raise ImportUncertain(f"import failed and its rollback is unconfirmed: {rollback}")
        raise

    try:
        board.push_commit(commit, description)
    except Exception as exc:
        raise ImportUncertain(
            f"KiCad did not confirm the import commit ({exc}). Inspect the board before retrying."
        ) from exc

    tracks = len(board.get_tracks())
    vias = len(board.get_vias())
    return {
        "removed": len(old),
        "lockedKept": kept,
        "created": len(items),
        "tracksAfter": tracks,
        "viasAfter": vias,
        "expectedAfter": kept + len(items),
        "matches": tracks + vias == kept + len(items),
        "moved": moved,
    }


def import_ses(board, ses_text: str, ses_name: str, reconcile=None) -> Dict[str, Any]:
    """Plan and apply a session on a kipy board. Returns the tool reply (without saving)."""
    facts, stack = board_facts(board)
    remapped: List[str] = []
    if reconcile is not None:
        ses_text, remapped = reconcile(ses_text, facts.net_names)
    session = read_session(ses_text)
    plan = plan_import(session, facts)
    applied = apply_plan(board, plan, stack, f"Import SES {ses_name}")

    reply: Dict[str, Any] = {
        "success": applied["matches"],
        "message": (
            f"Imported SES {ses_name} over IPC in one commit (not saved)"
            if applied["matches"]
            else "SES import committed, but the board's track and via count differs from the plan"
        ),
        "board_stats": {"tracks": applied["tracksAfter"], "vias": applied["viasAfter"]},
        "import": {
            "removed": applied["removed"],
            "lockedKept": applied["lockedKept"],
            "tracksCreated": sum(1 for t in plan.tracks if t.mid is None),
            "arcsCreated": sum(1 for t in plan.tracks if t.mid is not None),
            "viasCreated": len(plan.vias),
            "expectedAfter": applied["expectedAfter"],
        },
        "saved": False,
    }
    if remapped:
        reply["netsRemapped"] = sorted(set(remapped))
    if applied["moved"]:
        reply["placementMoved"] = applied["moved"]
    if plan.side_changes:
        reply["placementSideChangesNotApplied"] = sorted(plan.side_changes)
    if plan.skipped:
        reply["skipped"] = plan.skipped
    if plan.unknown_nets:
        reply["unknownNetsLeftUnconnected"] = sorted(set(plan.unknown_nets))
    if plan.ignored_shapes:
        reply["ignoredWireShapes"] = plan.ignored_shapes
    return reply
