"""
Wire Manager for KiCad Schematics

Handles wire creation using S-expression manipulation, similar to dynamic symbol loading.
kicad-skip's wire API doesn't support creating wires with standard parameters, so we
manipulate the .kicad_sch file directly.
"""

import logging
import math
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, List, Optional, Tuple

import sexpdata
from sexpdata import Symbol
from utils.file_io import read_text_preserve_newline, write_text_atomic
from utils.sexpr_format import dumps as kicad_dumps
from utils.sexpr_format import escape_sexpr_string, match_paren

logger = logging.getLogger("kicad_interface")

# Module-level Symbol constants — avoids repeated allocation on every call
_SYM_WIRE = Symbol("wire")
_SYM_PTS = Symbol("pts")
_SYM_XY = Symbol("xy")
_SYM_AT = Symbol("at")
_SYM_LABEL = Symbol("label")
_SYM_GLOBAL_LABEL = Symbol("global_label")
_SYM_HIERARCHICAL_LABEL = Symbol("hierarchical_label")
_SYM_STROKE = Symbol("stroke")
_SYM_WIDTH = Symbol("width")
_SYM_TYPE = Symbol("type")
_SYM_UUID = Symbol("uuid")
_SYM_SHEET_INSTANCES = Symbol("sheet_instances")
_SYM_JUNCTION = Symbol("junction")
_SYM_LIB_SYMBOLS = Symbol("lib_symbols")
_SYM_LIB_ID = Symbol("lib_id")
_SYM_MIRROR = Symbol("mirror")
_SYM_PIN = Symbol("pin")
_SYM_SYMBOL = Symbol("symbol")
_SYM_UNIT = Symbol("unit")
_IU_PER_MM = 10000

# batch_connect replace=True removes labels this close (per axis, mm) to a
# cleared position. The planner's "cleared by this batch" check uses the same
# value, so a label the write removes is never chosen as a wiring target.
REPLACE_TOLERANCE_MM = 0.5


def _iu(x: float, y: float) -> Tuple[int, int]:
    return round(float(x) * _IU_PER_MM), round(float(y) * _IU_PER_MM)


def _strictly_inside(p: Tuple[int, int], seg: Tuple[int, int, int, int]) -> bool:
    """True when point *p* lies on segment *seg* (integer units), not at an end."""
    px, py = p
    x1, y1, x2, y2 = seg
    if (px, py) in ((x1, y1), (x2, y2)):
        return False
    if (x2 - x1) * (py - y1) != (y2 - y1) * (px - x1):  # not collinear
        return False
    return min(x1, x2) <= px <= max(x1, x2) and min(y1, y2) <= py <= max(y1, y2)


def _find_insertion_point(content: str) -> int:
    """Find the right place to insert new elements in a .kicad_sch file.

    Looks for (sheet_instances (KiCad 8) first, falls back to inserting
    before the final closing paren (KiCad 9+).
    """
    marker = "(sheet_instances"
    pos = content.rfind(marker)
    if pos != -1:
        return pos
    pos = content.rfind(")")
    if pos == -1:
        raise ValueError("Could not find insertion point in schematic")
    return pos


def _text_insert(file_path: Path, sexp_text: str) -> bool:
    """Insert S-expression text into a .kicad_sch file preserving formatting."""
    content, newline = read_text_preserve_newline(file_path)

    insert_at = _find_insertion_point(content)
    # _find_insertion_point returns a raw character offset; on files where
    # the marker does not start its own line (sexpdata-written schematics
    # keep several forms on one line) splicing there lands the new element
    # mid-line, where line-based consumers can never find it (#298). Snap to
    # a line boundary, or break the line when the marker shares it.
    line_start = content.rfind("\n", 0, insert_at) + 1
    if content[line_start:insert_at].strip():
        sexp_text = "\n" + sexp_text
    else:
        insert_at = line_start
    content = content[:insert_at] + sexp_text + content[insert_at:]

    write_text_atomic(file_path, content, newline)
    return True


def _make_hierarchical_label_text(
    text: str,
    position: List[float],
    shape: str = "bidirectional",
    orientation: int = 0,
) -> str:
    """Generate a hierarchical_label S-expression as formatted text.

    orientation: 0=right (label points right, justify left),
                 180=left (label points left, justify right),
                 90/270=vertical.
    """
    uid = str(uuid.uuid4())
    justify = "right" if orientation == 180 else "left"
    return (
        f'\t(hierarchical_label "{escape_sexpr_string(text)}"\n'
        f"\t\t(shape {shape})\n"
        f"\t\t(at {position[0]} {position[1]} {orientation})\n"
        f"\t\t(effects\n"
        f"\t\t\t(font\n"
        f"\t\t\t\t(size 1.27 1.27)\n"
        f"\t\t\t)\n"
        f"\t\t\t(justify {justify})\n"
        f"\t\t)\n"
        f'\t\t(uuid "{uid}")\n'
        f"\t)\n"
    )


def _make_sheet_pin_text(
    pin_name: str,
    pin_type: str,
    position: List[float],
    orientation: int = 0,
) -> str:
    """Generate a sheet pin S-expression as formatted text (indented for inside sheet block).

    orientation: 0=right side of sheet box, 180=left side, 90=top, 270=bottom.
    The name text runs from the pin into the box, as eeschema writes it
    (SCH_SHEET_PIN::SetSide): right and top pins are right-justified, left
    and bottom pins left-justified.
    """
    uid = str(uuid.uuid4())
    justify = "left" if orientation in (180, 270) else "right"
    return (
        f'\t\t(pin "{escape_sexpr_string(pin_name)}" {pin_type}\n'
        f"\t\t\t(at {position[0]} {position[1]} {orientation})\n"
        f'\t\t\t(uuid "{uid}")\n'
        f"\t\t\t(effects\n"
        f"\t\t\t\t(font\n"
        f"\t\t\t\t\t(size 1.27 1.27)\n"
        f"\t\t\t\t)\n"
        f"\t\t\t\t(justify {justify})\n"
        f"\t\t\t)\n"
        f"\t\t)\n"
    )


def _wire_points(item: Any) -> Optional[List[Tuple[float, float]]]:
    """The stored ``(xy ...)`` points of a ``(wire ...)`` item, or None for anything else."""
    if not (isinstance(item, list) and len(item) > 0 and item[0] == _SYM_WIRE):
        return None
    for part in item[1:]:
        if isinstance(part, list) and len(part) > 0 and part[0] == _SYM_PTS:
            points = [
                (float(p[1]), float(p[2]))
                for p in part[1:]
                if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_XY
            ]
            return points if len(points) >= 2 else None
    return None


def _distance_to_segment(
    point: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float]
) -> float:
    """Shortest distance (mm) from ``point`` to the segment ``a``-``b``."""
    px, py = point
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


class WireManager:
    """Manage wires in KiCad schematics using S-expression manipulation"""

    # Regex to parse sub-unit names like "LM324_2_1" → (base="LM324", unit=2, style=1)
    # The sub-unit suffix is <base>_<unit>_<style> where unit and style are integers.
    # Assumes KiCad's <base>_<unit>_<style> convention (rightmost two underscore-separated numeric groups are unit/style); unparseable names fall back to including all pins via the else branch in _parse_lib_pins.
    _SUB_UNIT_RE = re.compile(r"^(.+)_(\d+)_(\d+)$")

    @staticmethod
    def add_wire(
        schematic_path: Path,
        start_point: List[float],
        end_point: List[float],
        stroke_width: float = 0,
        stroke_type: str = "default",
    ) -> bool:
        """
        Add a wire to the schematic using S-expression manipulation

        Args:
            schematic_path: Path to .kicad_sch file
            start_point: [x, y] coordinates for wire start
            end_point: [x, y] coordinates for wire end
            stroke_width: Wire width (default 0 for standard)
            stroke_type: Stroke type (default, solid, dashed, etc.)

        Returns:
            True if successful, False otherwise
        """
        try:
            # Read schematic
            sch_content, newline = read_text_preserve_newline(schematic_path)

            sch_data = sexpdata.loads(sch_content)

            # Break any existing wire that passes through a new endpoint (T-junction support)
            for pt in (start_point, end_point):
                splits = WireManager._break_wires_at_point(sch_data, pt)
                if splits:
                    logger.info(f"Broke {splits} wire(s) at new wire endpoint {pt}")

            # Create wire S-expression
            # Format: (wire (pts (xy x1 y1) (xy x2 y2)) (stroke (width N) (type default)) (uuid ...))
            wire_sexp = WireManager._make_wire_sexp(
                start_point, end_point, stroke_width, stroke_type
            )

            # Find insertion point (before sheet_instances on the root sheet,
            # or appended to the end on a hierarchical sub-sheet which has no
            # sheet_instances block).
            sheet_instances_index = None
            for i, item in enumerate(sch_data):
                if isinstance(item, list) and len(item) > 0 and item[0] == _SYM_SHEET_INSTANCES:
                    sheet_instances_index = i
                    break

            if sheet_instances_index is None:
                # Sub-sheets in hierarchical designs don't have (sheet_instances).
                sheet_instances_index = len(sch_data)

            # Insert wire before sheet_instances (or at end for sub-sheets)
            sch_data.insert(sheet_instances_index, wire_sexp)
            logger.info(f"Injected wire from {start_point} to {end_point}")

            WireManager.sync_junctions(sch_data)

            # Write back
            write_text_atomic(schematic_path, kicad_dumps(sch_data), newline)

            logger.info(f"Successfully added wire to {schematic_path.name}")
            return True

        except Exception as e:
            logger.error(f"Error adding wire: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def add_polyline_wire(
        schematic_path: Path,
        points: List[List[float]],
        stroke_width: float = 0,
        stroke_type: str = "default",
    ) -> bool:
        """
        Add a multi-segment wire (polyline) to the schematic

        Args:
            schematic_path: Path to .kicad_sch file
            points: List of [x, y] coordinates for each point in the path
            stroke_width: Wire width
            stroke_type: Stroke type

        Returns:
            True if successful, False otherwise
        """
        try:
            if len(points) < 2:
                logger.error("Polyline requires at least 2 points")
                return False

            # Read schematic
            sch_content, newline = read_text_preserve_newline(schematic_path)

            sch_data = sexpdata.loads(sch_content)

            # Break any existing wire at the outer endpoints of the new path
            for pt in (points[0], points[-1]):
                splits = WireManager._break_wires_at_point(sch_data, pt)
                if splits:
                    logger.info(f"Broke {splits} wire(s) at new polyline endpoint {pt}")

            # KiCAD wire elements only support exactly 2 pts each.
            # Split N waypoints into N-1 individual wire segments.
            wire_sexps = [
                WireManager._make_wire_sexp(points[i], points[i + 1], stroke_width, stroke_type)
                for i in range(len(points) - 1)
            ]

            # Find insertion point (before sheet_instances on the root sheet,
            # or appended to the end on a hierarchical sub-sheet which has no
            # sheet_instances block).
            sheet_instances_index = None
            for i, item in enumerate(sch_data):
                if isinstance(item, list) and len(item) > 0 and item[0] == _SYM_SHEET_INSTANCES:
                    sheet_instances_index = i
                    break

            if sheet_instances_index is None:
                # Sub-sheets in hierarchical designs don't have (sheet_instances).
                sheet_instances_index = len(sch_data)

            # Insert all segments (in reverse so order is preserved after inserts)
            for wire_sexp in reversed(wire_sexps):
                sch_data.insert(sheet_instances_index, wire_sexp)
            logger.info(
                f"Injected {len(wire_sexps)} wire segments for {len(points)}-point polyline"
            )

            WireManager.sync_junctions(sch_data)

            # Write back
            write_text_atomic(schematic_path, kicad_dumps(sch_data), newline)

            logger.info(f"Successfully added polyline wire to {schematic_path.name}")
            return True

        except Exception as e:
            logger.error(f"Error adding polyline wire: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def _make_label_sexp(
        text: str, position: List[float], label_type: str, orientation: int
    ) -> list:
        """The S-expression of one net label, as add_label writes it."""
        # Orientation-aware justify: KiCAD flips horizontal alignment for 180°/270°
        justify_h = Symbol("right") if orientation in (180, 270) else Symbol("left")
        justify_expr = [Symbol("justify"), justify_h]
        if label_type == "label":
            justify_expr.append(Symbol("bottom"))
        return [
            Symbol(label_type),
            text,
            [Symbol("at"), position[0], position[1], orientation],
            [
                Symbol("effects"),
                [Symbol("font"), [Symbol("size"), 1.27, 1.27]],
                justify_expr,
            ],
            [Symbol("uuid"), str(uuid.uuid4())],
        ]

    @staticmethod
    def _label_to_clear(item: Any, net: str, position: List[float], tolerance: float) -> bool:
        """True for a label batch_connect replace=True removes at *position*.

        That is any local label there, whatever its text (the pin is getting a
        new net), and a global or hierarchical label there carrying *net*.
        """
        if not (isinstance(item, list) and len(item) > 1):
            return False
        if item[0] == _SYM_LABEL:
            pass
        elif item[0] in (_SYM_GLOBAL_LABEL, _SYM_HIERARCHICAL_LABEL) and item[1] == net:
            pass
        else:
            return False
        at = next(
            (p for p in item[1:] if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_AT),
            None,
        )
        if at is None:
            return False
        return (
            abs(float(at[1]) - float(position[0])) < tolerance
            and abs(float(at[2]) - float(position[1])) < tolerance
        )

    @staticmethod
    def _wire_keys(sch_data: list) -> set:
        """The unordered endpoint pairs of every two-point wire in *sch_data*."""
        keys = set()
        for item in sch_data:
            if not (isinstance(item, list) and item and item[0] == _SYM_WIRE):
                continue
            pts = next(
                (p for p in item[1:] if isinstance(p, list) and p and p[0] == _SYM_PTS), None
            )
            if pts is None:
                continue
            xy = [
                (round(float(p[1]), 3), round(float(p[2]), 3))
                for p in pts[1:]
                if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_XY
            ]
            if len(xy) == 2:
                keys.add(frozenset(xy))
        return keys

    @staticmethod
    def pin_label_wires(sch_data: list, pins: List[List[float]]) -> List[dict]:
        """Two-point wires that run from one of *pins* to a label.

        batch_connect's stubLength draws exactly this: a wire out of the pin
        with the net label at its far end. replace=True has to know about such
        wires from an earlier run, whatever stub length that run used, or the
        old label keeps the pin on its old net next to the new one.

        Each result is a dict with "pin" and "far" ([x, y]), "local" (texts of
        the local labels at the far end), "other" ((kind, text) of global and
        hierarchical labels there), "far_is_pin" (another pin sits at the far
        end, as in a "wired to existing label" wire) and "far_shared" (another
        wire also ends at or passes through the far end). Wires whose far end
        carries no label are not returned. Positions match exactly, in KiCad's
        internal units, the way KiCad decides connectivity.
        """
        wanted = {_iu(p[0], p[1]): [float(p[0]), float(p[1])] for p in pins}
        if not wanted:
            return []
        segs = []
        for item in sch_data:
            parsed = WireManager._parse_wire(item)
            if parsed is not None:
                segs.append((_iu(*parsed[0]), _iu(*parsed[1]), parsed[0], parsed[1]))
        labels: dict = {}
        for item in sch_data:
            if not (
                isinstance(item, list)
                and len(item) > 1
                and item[0] in (_SYM_LABEL, _SYM_GLOBAL_LABEL, _SYM_HIERARCHICAL_LABEL)
            ):
                continue
            at = next(
                (p for p in item[1:] if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_AT),
                None,
            )
            if at is not None:
                labels.setdefault(_iu(at[1], at[2]), []).append((str(item[0]), str(item[1])))
        all_pins = {_iu(x, y) for x, y in WireManager._collect_pin_positions(sch_data)}

        found = []
        for i, (a, b, a_mm, b_mm) in enumerate(segs):
            for here, far, far_mm in ((a, b, b_mm), (b, a, a_mm)):
                if here not in wanted or far == here or far not in labels:
                    continue
                at_far = labels[far]
                shared = any(
                    j != i and (far in (c, d) or _strictly_inside(far, (*c, *d)))
                    for j, (c, d, _, _) in enumerate(segs)
                )
                found.append(
                    {
                        "pin": wanted[here],
                        "far": [float(far_mm[0]), float(far_mm[1])],
                        "local": [t for k, t in at_far if k == "label"],
                        "other": [(k, t) for k, t in at_far if k != "label"],
                        "far_is_pin": far in all_pins,
                        "far_shared": shared,
                    }
                )
        return found

    @staticmethod
    def add_labels_and_wires(
        schematic_path: Path,
        labels: List[Tuple[str, List[float], str, int]],
        wires: List[Tuple[List[float], List[float]]],
        clear: Optional[List[Tuple[str, List[float]]]] = None,
        tolerance: float = REPLACE_TOLERANCE_MM,
        remove_wires: Optional[List[Tuple[List[float], List[float]]]] = None,
    ) -> bool:
        """Add several labels and wires in one read-modify-write of the file.

        *labels* holds (text, position, label_type, orientation) tuples and
        *wires* (start, end) pairs. The result is the same as calling add_label
        and add_wire once per item, in that order, but the file is parsed and
        written once instead of once per item. On a large sheet a parse plus a
        write costs about a second, so a per-item batch of a dozen labels ran
        past the bridge's 30 s timeout and the worker was restarted mid-batch,
        leaving only some of the labels written.

        *clear* holds (net, position) pairs, for batch_connect's replace=True:
        before anything is added, every local label within *tolerance* of
        *position*, and every global or hierarchical label of *net* there, is
        removed. Removal and insertion are the same write, so if the write
        fails the old labels are still in the file, rather than gone with
        nothing new in their place.

        *remove_wires* holds (start, end) pairs: every two-point wire with
        exactly those endpoints (either direction) is removed in the same pass,
        for replace=True's old stub wires (see pin_label_wires).

        A wire whose two endpoints already belong to a wire in the file is not
        added again, so re-running a stub batch does not stack a second wire
        on the first.
        """
        clear = clear or []
        drop = {frozenset((_iu(*s), _iu(*e))) for s, e in (remove_wires or [])}
        if not labels and not wires and not clear and not drop:
            return True
        try:
            with open(schematic_path, "r", encoding="utf-8") as f:
                sch_data = sexpdata.loads(f.read())

            if clear or drop:
                kept = []
                removed = dropped = 0
                for item in sch_data:
                    if any(WireManager._label_to_clear(item, n, p, tolerance) for n, p in clear):
                        removed += 1
                        continue
                    if drop:
                        parsed = WireManager._parse_wire(item)
                        if parsed and frozenset((_iu(*parsed[0]), _iu(*parsed[1]))) in drop:
                            dropped += 1
                            continue
                    kept.append(item)
                sch_data[:] = kept
                if removed or dropped:
                    logger.info(f"Cleared {removed} label(s) and {dropped} wire(s) for replacement")

            new_items = [
                WireManager._make_label_sexp(text, position, label_type, orientation)
                for text, position, label_type, orientation in labels
            ]
            present = WireManager._wire_keys(sch_data)
            for start, end in wires:
                key = frozenset(
                    (
                        (round(float(start[0]), 3), round(float(start[1]), 3)),
                        (round(float(end[0]), 3), round(float(end[1]), 3)),
                    )
                )
                if key in present:
                    continue
                present.add(key)
                for pt in (start, end):
                    WireManager._break_wires_at_point(sch_data, pt)
                new_items.append(WireManager._make_wire_sexp(start, end, 0, "default"))
            # After _break_wires_at_point, so the index accounts for any split segments.
            insert_at = next(
                (
                    i
                    for i, item in enumerate(sch_data)
                    if isinstance(item, list) and item and item[0] == _SYM_SHEET_INSTANCES
                ),
                len(sch_data),
            )
            sch_data[insert_at:insert_at] = new_items
            if wires or drop:
                WireManager.sync_junctions(sch_data)

            with open(schematic_path, "w", encoding="utf-8", newline="") as f:
                f.write(kicad_dumps(sch_data))
            logger.info(
                f"Added {len(labels)} label(s) and {len(wires)} wire(s) to {schematic_path.name}"
            )
            return True
        except Exception as e:
            logger.error(f"Error adding labels and wires: {e}")
            return False

    @staticmethod
    def add_label(
        schematic_path: Path,
        text: str,
        position: List[float],
        label_type: str = "label",
        orientation: int = 0,
    ) -> bool:
        """
        Add a net label to the schematic

        Args:
            schematic_path: Path to .kicad_sch file
            text: Label text (net name)
            position: [x, y] coordinates for label
            label_type: Type of label ('label', 'global_label', 'hierarchical_label')
            orientation: Rotation angle (0, 90, 180, 270)

        Returns:
            True if successful, False otherwise
        """
        try:
            sch_content, newline = read_text_preserve_newline(schematic_path)

            sch_data = sexpdata.loads(sch_content)
            label_sexp = WireManager._make_label_sexp(text, position, label_type, orientation)

            sheet_instances_index = None
            for i, item in enumerate(sch_data):
                if isinstance(item, list) and len(item) > 0 and item[0] == _SYM_SHEET_INSTANCES:
                    sheet_instances_index = i
                    break

            if sheet_instances_index is None:
                # Sub-sheets in hierarchical designs don't have (sheet_instances).
                sheet_instances_index = len(sch_data)

            sch_data.insert(sheet_instances_index, label_sexp)

            write_text_atomic(schematic_path, kicad_dumps(sch_data), newline)

            logger.info(f"Successfully added label '{text}' to {schematic_path.name}")
            return True

        except Exception as e:
            logger.error(f"Error adding label: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def _parse_wire(
        wire_item: Any,
    ) -> Optional[Tuple[Tuple[float, float], Tuple[float, float], float, str]]:
        """
        Parse a wire S-expression item in a single pass.
        Returns ((x1,y1), (x2,y2), stroke_width, stroke_type), or None if not a valid wire.
        """
        if not (isinstance(wire_item, list) and len(wire_item) >= 2 and wire_item[0] == _SYM_WIRE):
            return None
        start = end = None
        stroke_width: float = 0
        stroke_type: str = "default"
        for part in wire_item[1:]:
            if not isinstance(part, list) or not part:
                continue
            tag = part[0]
            if tag == _SYM_PTS:
                found: List[Tuple[float, float]] = []
                for p in part[1:]:
                    if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_XY:
                        found.append((float(p[1]), float(p[2])))
                        if len(found) == 2:
                            break
                if len(found) == 2:
                    start, end = found[0], found[1]
            elif tag == _SYM_STROKE:
                for sp in part[1:]:
                    if isinstance(sp, list) and len(sp) >= 2:
                        if sp[0] == _SYM_WIDTH:
                            stroke_width = sp[1]
                        elif sp[0] == _SYM_TYPE:
                            stroke_type = str(sp[1])
        if start is not None and end is not None:
            return start, end, stroke_width, stroke_type
        return None

    @staticmethod
    def _point_strictly_on_wire(
        px: float,
        py: float,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        eps: float = 1e-6,
    ) -> bool:
        """
        Return True if (px, py) lies strictly between (x1,y1) and (x2,y2)
        on a horizontal or vertical wire segment (not at either endpoint).
        """
        if abs(y1 - y2) < eps:  # horizontal wire
            if abs(py - y1) > eps:
                return False
            lo, hi = min(x1, x2), max(x1, x2)
            return lo + eps < px < hi - eps
        if abs(x1 - x2) < eps:  # vertical wire
            if abs(px - x1) > eps:
                return False
            lo, hi = min(y1, y2), max(y1, y2)
            return lo + eps < py < hi - eps
        return False

    @staticmethod
    def _make_wire_sexp(
        start: List[float],
        end: List[float],
        stroke_width: float = 0,
        stroke_type: str = "default",
    ) -> list:
        return [
            _SYM_WIRE,
            [_SYM_PTS, [_SYM_XY, start[0], start[1]], [_SYM_XY, end[0], end[1]]],
            [_SYM_STROKE, [_SYM_WIDTH, stroke_width], [_SYM_TYPE, Symbol(stroke_type)]],
            [_SYM_UUID, str(uuid.uuid4())],
        ]

    @staticmethod
    def _break_wires_at_point(sch_data: list, position: List[float]) -> int:
        """
        Split any wire segment that passes through *position* as a strict
        midpoint (i.e. position is not an existing endpoint).  Mirrors
        KiCAD's SCH_LINE_WIRE_BUS_TOOL::BreakSegments behaviour.

        Returns the number of wires split.
        """
        px, py = float(position[0]), float(position[1])
        splits = 0
        i = 0
        while i < len(sch_data):
            parsed = WireManager._parse_wire(sch_data[i])
            if parsed is not None:
                (x1, y1), (x2, y2), stroke_width, stroke_type = parsed
                if WireManager._point_strictly_on_wire(px, py, x1, y1, x2, y2):
                    seg_a = WireManager._make_wire_sexp(
                        [x1, y1], [px, py], stroke_width, stroke_type
                    )
                    seg_b = WireManager._make_wire_sexp(
                        [px, py], [x2, y2], stroke_width, stroke_type
                    )
                    sch_data[i : i + 1] = [seg_a, seg_b]
                    logger.info(f"Split wire ({x1},{y1})->({x2},{y2}) at ({px},{py})")
                    splits += 1
                    i += 2  # skip the two new segments
                    continue
            i += 1
        return splits

    @staticmethod
    def _collect_wire_endpoints(sch_data: list) -> List[Tuple[float, float]]:
        """Return all (x, y) endpoints for every wire in sch_data."""
        endpoints: List[Tuple[float, float]] = []
        for item in sch_data:
            parsed = WireManager._parse_wire(item)
            if parsed is not None:
                (x1, y1), (x2, y2), _, _ = parsed
                endpoints.append((x1, y1))
                endpoints.append((x2, y2))
        return endpoints

    @staticmethod
    def _collect_wire_segments_iu(sch_data: list) -> List[Tuple[int, int, int, int]]:
        """Every wire as (x1, y1, x2, y2) in KiCad internal units."""
        segments = []
        for item in sch_data:
            parsed = WireManager._parse_wire(item)
            if parsed is not None:
                (x1, y1), (x2, y2), _, _ = parsed
                segments.append(
                    (
                        round(x1 * _IU_PER_MM),
                        round(y1 * _IU_PER_MM),
                        round(x2 * _IU_PER_MM),
                        round(y2 * _IU_PER_MM),
                    )
                )
        return segments

    @staticmethod
    def _get_existing_junctions(sch_data: list) -> dict:
        """Return {(iu_x, iu_y): index_in_sch_data} for every junction element."""
        result: dict = {}
        for i, item in enumerate(sch_data):
            if not (isinstance(item, list) and len(item) > 0 and item[0] == _SYM_JUNCTION):
                continue
            at_entry = next(
                (p for p in item[1:] if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_AT),
                None,
            )
            if at_entry is None:
                continue
            x, y = float(at_entry[1]), float(at_entry[2])
            result[(round(x * _IU_PER_MM), round(y * _IU_PER_MM))] = i
        return result

    @staticmethod
    def _make_junction_sexp(x: float, y: float, diameter: float = 0) -> list:
        return [
            _SYM_JUNCTION,
            [_SYM_AT, x, y],
            [Symbol("diameter"), diameter],
            [Symbol("color"), 0, 0, 0, 0],
            [_SYM_UUID, str(uuid.uuid4())],
        ]

    @staticmethod
    def _parse_lib_pins(sym_def: list, unit: int = 1) -> List[Tuple[float, float]]:
        """Extract pin local (x, y) positions for *unit* from a lib_symbols symbol definition.

        Only collects pins from sub-unit symbols whose parsed unit number matches *unit*
        OR is 0 (the "common" body drawn on every unit, e.g. power pins on an op-amp).
        Sub-units whose unit index is neither *unit* nor 0 are skipped entirely.

        If the lib_symbols entry has no nested (symbol ...) children at all (rare, simple
        defs), falls back to collecting every (pin ...) directly from the top-level entry.

        Uses a stack instead of recursion to handle nested sub-unit symbols.
        """
        pins: List[Tuple[float, float]] = []

        # Separate top-level direct children into sub-unit symbols vs other nodes.
        sub_units: list = []
        direct_pins: list = []
        for child in sym_def[1:]:
            if not isinstance(child, list) or not child:
                continue
            if child[0] == _SYM_SYMBOL:
                sub_units.append(child)
            elif child[0] == _SYM_PIN:
                direct_pins.append(child)

        if not sub_units:
            # Fallback: simple definition with no nested sub-unit symbols — collect all pins.
            nodes_to_search = direct_pins
        else:
            # Filter sub-units by parsed unit number.
            nodes_to_search = []
            for sub in sub_units:
                sub_name = (
                    sub[1]
                    if len(sub) > 1 and isinstance(sub[1], str)
                    else str(sub[1]) if len(sub) > 1 else ""
                )
                m = WireManager._SUB_UNIT_RE.match(sub_name)
                if m:
                    sub_unit_num = int(m.group(2))
                    if sub_unit_num == unit or sub_unit_num == 0:
                        nodes_to_search.extend(sub[1:])
                else:
                    # Name doesn't match the expected pattern — include it (fail-safe).
                    logger.debug(
                        "lib_symbols sub-unit name %r did not match <base>_<unit>_<style>; "
                        "including all its pins as fallback",
                        sub_name,
                    )
                    nodes_to_search.extend(sub[1:])

        # Walk the selected nodes to collect (pin ...) entries via stack.
        stack: list = list(nodes_to_search)
        while stack:
            node = stack.pop()
            if not isinstance(node, list) or not node:
                continue
            if node[0] == _SYM_PIN:
                at = next(
                    (
                        p
                        for p in node[1:]
                        if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_AT
                    ),
                    None,
                )
                if at:
                    pins.append((float(at[1]), float(at[2])))
                continue  # don't recurse into pin sub-expressions
            stack.extend(node[1:])
        return pins

    @staticmethod
    def _collect_pin_positions(sch_data: list) -> List[Tuple[float, float]]:
        """Return world (x, y) positions for every placed component pin in sch_data.

        Parses lib_symbols for pin local coordinates (unit-aware), then applies the
        shared, eeschema-verified transform (WireDragger.pin_world_xy) to each pin.
        """
        from commands.wire_dragger import WireDragger

        # Build {lib_id: sym_def} from the embedded lib_symbols section.
        # We defer pin extraction until we know which unit each placed instance uses.
        lib_sym_defs: dict = {}
        for item in sch_data:
            if not (isinstance(item, list) and len(item) > 0 and item[0] == _SYM_LIB_SYMBOLS):
                continue
            for sym_def in item[1:]:
                if not (
                    isinstance(sym_def, list) and len(sym_def) > 1 and sym_def[0] == _SYM_SYMBOL
                ):
                    continue
                lib_id = sym_def[1] if isinstance(sym_def[1], str) else str(sym_def[1])
                lib_sym_defs[lib_id] = sym_def
            break

        # Transform each placed symbol's pins to world coordinates
        world_positions: List[Tuple[float, float]] = []
        for item in sch_data:
            if not (isinstance(item, list) and len(item) > 0 and item[0] == _SYM_SYMBOL):
                continue
            lib_id_part = next(
                (
                    p
                    for p in item[1:]
                    if isinstance(p, list) and len(p) >= 2 and p[0] == _SYM_LIB_ID
                ),
                None,
            )
            if lib_id_part is None:
                continue  # not a placed instance (e.g. sub-unit inside lib_symbols)
            lib_id = lib_id_part[1] if isinstance(lib_id_part[1], str) else str(lib_id_part[1])

            # Read the placed unit number (default 1 for single-unit parts).
            unit_part = next(
                (p for p in item[1:] if isinstance(p, list) and len(p) >= 2 and p[0] == _SYM_UNIT),
                None,
            )
            unit_num = int(unit_part[1]) if unit_part is not None else 1

            at_part = next(
                (p for p in item[1:] if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_AT),
                None,
            )
            if at_part is None:
                continue
            sym_x, sym_y = float(at_part[1]), float(at_part[2])
            rotation = float(at_part[3]) if len(at_part) > 3 else 0.0

            mirror_x = mirror_y = False
            for part in item[1:]:
                if isinstance(part, list) and len(part) >= 2 and part[0] == _SYM_MIRROR:
                    if part[1] == Symbol("x"):
                        mirror_x = True
                    elif part[1] == Symbol("y"):
                        mirror_y = True

            sym_def = lib_sym_defs.get(lib_id)
            if sym_def is None:
                continue
            local_pins = WireManager._parse_lib_pins(sym_def, unit=unit_num)

            for lx, ly in local_pins:
                # Use the shared transform. Previously this loop duplicated it
                # with the mirror applied *before* the rotation and an inverted
                # rotation sign, which mislocated pins of rotated+mirrored symbols
                # (e.g. a diode at rotation 90 + mirror x).
                world_positions.append(
                    WireDragger.pin_world_xy(lx, ly, sym_x, sym_y, rotation, mirror_x, mirror_y)
                )

        return world_positions

    @staticmethod
    def sync_junctions(sch_data: list) -> Tuple[int, int]:
        """Add missing junctions and remove stale ones in sch_data in-place.

        A junction is needed at any point where the total of wire endpoints plus
        component pin positions is ≥ 3 and at least one wire endpoint is present.
        This covers wire-only T/X junctions and wire-meets-pin-with-another-wire cases.
        An existing junction is also kept where it joins a pin or a second wire to
        the middle of a wire.

        Returns (added_count, removed_count).
        """
        from collections import Counter

        wire_endpoints = WireManager._collect_wire_endpoints(sch_data)
        wire_iu: Counter = Counter(
            (round(x * _IU_PER_MM), round(y * _IU_PER_MM)) for x, y in wire_endpoints
        )

        pin_positions = WireManager._collect_pin_positions(sch_data)
        pin_iu: Counter = Counter(
            (round(x * _IU_PER_MM), round(y * _IU_PER_MM)) for x, y in pin_positions
        )

        # A wire end on the interior of another wire (a T drawn without
        # splitting the through-wire) connects only with a junction there:
        # without one KiCad leaves it open, and a junction already there was
        # removed as stale. The through-wire counts as two connections, as
        # its two halves would if KiCad's editor had split it. A pin sitting
        # mid-wire is deliberately not counted: KiCad treats it as
        # unconnected, and dotting it would change the netlist.
        through_iu: Counter = Counter()
        segments = WireManager._collect_wire_segments_iu(sch_data)
        for iu in wire_iu:
            through_iu[iu] = 2 * sum(1 for seg in segments if _strictly_inside(iu, seg))

        # wire_iu.items() guarantees wire_cnt >= 1, so no extra guard needed
        needed_iu = {
            iu
            for iu, wire_cnt in wire_iu.items()
            if wire_cnt + pin_iu.get(iu, 0) + through_iu[iu] >= 3
        }

        existing = WireManager._get_existing_junctions(sch_data)
        existing_iu = set(existing.keys())

        # A junction someone placed where a pin sits mid-wire, or where two
        # wires cross, is what joins them in KiCad. It is never added here, but
        # removing one cuts a working connection anywhere on the sheet, however
        # far away the edit was.
        joining_iu = {
            iu
            for iu in existing_iu
            if wire_iu[iu]
            + pin_iu.get(iu, 0)
            + 2 * sum(1 for seg in segments if _strictly_inside(iu, seg))
            >= 3
        }

        # Remove stale junctions; work in reverse index order to avoid shifting
        stale_indices = sorted(
            [existing[iu] for iu in existing_iu - needed_iu - joining_iu], reverse=True
        )
        for idx in stale_indices:
            del sch_data[idx]
        removed = len(stale_indices)

        # Locate insertion point for new junctions
        sheet_instances_index = None
        for i, item in enumerate(sch_data):
            if isinstance(item, list) and len(item) > 0 and item[0] == _SYM_SHEET_INSTANCES:
                sheet_instances_index = i
                break

        # A hierarchical sub-sheet has no (sheet_instances): append at the end,
        # as add_label and add_wire do. Skipping the insert there left every
        # junction a sub-sheet needed unwritten, so tool-drawn T's on any
        # child sheet stayed open.
        if sheet_instances_index is None:
            sheet_instances_index = len(sch_data)

        to_add = needed_iu - existing_iu
        added = 0
        for iu_x, iu_y in to_add:
            x = iu_x / _IU_PER_MM
            y = iu_y / _IU_PER_MM
            sch_data.insert(sheet_instances_index, WireManager._make_junction_sexp(x, y))
            sheet_instances_index += 1
            added += 1

        if added or removed:
            logger.info(f"sync_junctions: added {added}, removed {removed}")
        return added, removed

    @staticmethod
    def add_no_connect(schematic_path: Path, position: List[float]) -> bool:
        """
        Add a no-connect flag to the schematic

        Args:
            schematic_path: Path to .kicad_sch file
            position: [x, y] coordinates for no-connect flag

        Returns:
            True if successful, False otherwise
        """
        try:
            # Read schematic
            sch_content, newline = read_text_preserve_newline(schematic_path)

            sch_data = sexpdata.loads(sch_content)

            # Create no_connect S-expression
            # Format: (no_connect (at x y) (uuid ...))
            no_connect_sexp = [
                Symbol("no_connect"),
                [Symbol("at"), position[0], position[1]],
                [Symbol("uuid"), str(uuid.uuid4())],
            ]

            # Find insertion point
            sheet_instances_index = None
            for i, item in enumerate(sch_data):
                if isinstance(item, list) and len(item) > 0 and item[0] == _SYM_SHEET_INSTANCES:
                    sheet_instances_index = i
                    break

            if sheet_instances_index is None:
                # Hierarchical sub-sheets have no (sheet_instances); append at
                # the end, as add_label does. Returning False here made every
                # no-connect on a child sheet fail.
                sheet_instances_index = len(sch_data)

            # Insert no_connect
            sch_data.insert(sheet_instances_index, no_connect_sexp)
            logger.info(f"Injected no-connect at {position}")

            # Write back
            write_text_atomic(schematic_path, kicad_dumps(sch_data), newline)

            logger.info(f"Successfully added no-connect to {schematic_path.name}")
            return True

        except Exception as e:
            logger.error(f"Error adding no-connect: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def delete_wire(
        schematic_path: Path,
        start_point: List[float],
        end_point: List[float],
        tolerance: float = 0.5,
    ) -> bool:
        """
        Delete a wire from the schematic matching given start/end coordinates.

        One call removes one ``(wire)`` segment: both of its stored end points must lie
        within ``tolerance`` of ``start_point`` and ``end_point`` (in either order). A run
        that KiCad split into several segments, at a junction or a T, is not matched as a
        whole; ``wires_touching`` lists the segments at each point so a caller can say why.

        Args:
            schematic_path: Path to .kicad_sch file
            start_point: [x, y] coordinates for wire start
            end_point: [x, y] coordinates for wire end
            tolerance: Maximum coordinate difference to consider a match (mm)

        Returns:
            True if a wire was found and removed, False otherwise
        """
        try:
            sch_content, newline = read_text_preserve_newline(schematic_path)

            sch_data = sexpdata.loads(sch_content)

            sx, sy = start_point
            ex, ey = end_point

            for i, item in enumerate(sch_data):
                points = _wire_points(item)
                if points is None:
                    continue

                (x1, y1), (x2, y2) = points[0], points[-1]

                match_fwd = (
                    abs(x1 - sx) < tolerance
                    and abs(y1 - sy) < tolerance
                    and abs(x2 - ex) < tolerance
                    and abs(y2 - ey) < tolerance
                )
                match_rev = (
                    abs(x1 - ex) < tolerance
                    and abs(y1 - ey) < tolerance
                    and abs(x2 - sx) < tolerance
                    and abs(y2 - sy) < tolerance
                )

                if match_fwd or match_rev:
                    del sch_data[i]
                    WireManager.sync_junctions(sch_data)
                    write_text_atomic(schematic_path, kicad_dumps(sch_data), newline)
                    logger.info(f"Deleted wire from {start_point} to {end_point}")
                    return True

            logger.warning(f"No matching wire found for {start_point} to {end_point}")
            return False

        except Exception as e:
            logger.error(f"Error deleting wire: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def wires_touching(
        schematic_path: Path, point: List[float], tolerance: float = 0.5
    ) -> List[dict]:
        """Wire segments that end at, or pass through, ``point`` (within ``tolerance`` mm).

        Each entry gives the segment's stored ``start`` and ``end`` (as written in the
        file) and ``at``: "start" or "end" when that stored end point is the one near
        ``point``, "middle" when the segment passes through it. Used to explain a
        ``delete_wire`` miss (#521): the usual cause is a run split into several
        segments, or a point that is not where the wire is stored.
        """
        content, _newline = read_text_preserve_newline(schematic_path)
        target = (float(point[0]), float(point[1]))
        found: List[dict] = []
        for item in sexpdata.loads(content):
            points = _wire_points(item)
            if points is None:
                continue
            start, end = points[0], points[-1]
            # Same per-axis test as delete_wire, so "at" agrees with what a delete matches.
            if max(abs(start[0] - target[0]), abs(start[1] - target[1])) < tolerance:
                at = "start"
            elif max(abs(end[0] - target[0]), abs(end[1] - target[1])) < tolerance:
                at = "end"
            elif any(
                _distance_to_segment(target, a, b) < tolerance for a, b in zip(points, points[1:])
            ):
                at = "middle"
            else:
                continue
            found.append(
                {
                    "start": {"x": start[0], "y": start[1]},
                    "end": {"x": end[0], "y": end[1]},
                    "at": at,
                }
            )
        return found

    @staticmethod
    def delete_label(
        schematic_path: Path,
        net_name: str,
        position: Optional[List[float]] = None,
        tolerance: float = 0.5,
    ) -> bool:
        """
        Delete a net label from the schematic by name (and optionally position).

        Args:
            schematic_path: Path to .kicad_sch file
            net_name: Net label text to match
            position: Optional [x, y] to disambiguate when multiple labels share a name
            tolerance: Maximum coordinate difference to consider a match (mm)

        Returns:
            True if a label was found and removed, False otherwise
        """
        try:
            sch_content, newline = read_text_preserve_newline(schematic_path)

            sch_data = sexpdata.loads(sch_content)

            _LABEL_TYPES = {_SYM_LABEL, _SYM_GLOBAL_LABEL, _SYM_HIERARCHICAL_LABEL}

            if position is None:
                # Refuse a bare-name delete when the name is ambiguous: silently
                # removing the first match has destroyed the wrong label before
                # (the caller thought coordinates were being honoured). Report
                # every candidate position so the caller can disambiguate.
                candidates = []
                for item in sch_data:
                    if not (isinstance(item, list) and len(item) > 1 and item[0] in _LABEL_TYPES):
                        continue
                    if item[1] != net_name:
                        continue
                    at_entry = next(
                        (
                            p
                            for p in item[1:]
                            if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_AT
                        ),
                        None,
                    )
                    if at_entry is not None:
                        candidates.append((float(at_entry[1]), float(at_entry[2])))
                if len(candidates) > 1:
                    listing = ", ".join(f"({x}, {y})" for x, y in candidates)
                    raise ValueError(
                        f"Label '{net_name}' appears {len(candidates)} times "
                        f"(at {listing}); pass position to select which one to delete"
                    )

            for i, item in enumerate(sch_data):
                if not (isinstance(item, list) and len(item) > 0 and item[0] in _LABEL_TYPES):
                    continue

                # Second element is the label text
                if len(item) < 2 or item[1] != net_name:
                    continue

                if position is not None:
                    # Find (at x y ...) sub-expression and check coordinates
                    at_entry = next(
                        (
                            p
                            for p in item[1:]
                            if isinstance(p, list) and len(p) >= 3 and p[0] == _SYM_AT
                        ),
                        None,
                    )
                    if at_entry is None:
                        continue
                    lx, ly = float(at_entry[1]), float(at_entry[2])
                    if not (
                        abs(lx - position[0]) < tolerance and abs(ly - position[1]) < tolerance
                    ):
                        continue

                del sch_data[i]
                write_text_atomic(schematic_path, kicad_dumps(sch_data), newline)
                logger.info(f"Deleted label '{net_name}'")
                return True

            logger.warning(f"No matching label found for '{net_name}'")
            return False

        except ValueError:
            # Ambiguity refusal — propagate so the caller sees the candidate
            # positions instead of a generic "not found".
            raise
        except Exception as e:
            logger.error(f"Error deleting label: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def create_orthogonal_path(
        start: List[float], end: List[float], prefer_horizontal_first: bool = True
    ) -> List[List[float]]:
        """
        Create an orthogonal (right-angle) path between two points

        Args:
            start: [x, y] start coordinates
            end: [x, y] end coordinates
            prefer_horizontal_first: If True, route horizontally first, else vertically first

        Returns:
            List of points defining the path: [start, corner, end]
        """
        x1, y1 = start
        x2, y2 = end

        if prefer_horizontal_first:
            # Route: start → (x2, y1) → end
            corner = [x2, y1]
        else:
            # Route: start → (x1, y2) → end
            corner = [x1, y2]

        # If start and end are already aligned, return direct path
        if x1 == x2 or y1 == y2:
            return [start, end]

        return [start, corner, end]

    @staticmethod
    def list_texts(schematic_path: Path) -> Optional[List[Any]]:
        """Return all free-form text annotations (SCH_TEXT) in a schematic.

        Each entry is a dict with keys: text, position (x/y), angle,
        font_size, bold, italic, justify, uuid.
        Returns None on parse error.
        """
        try:
            with open(schematic_path, "r", encoding="utf-8") as f:
                sch_data = sexpdata.loads(f.read())

            _SYM_TEXT = Symbol("text")
            _SYM_EFFECTS = Symbol("effects")
            _SYM_FONT = Symbol("font")
            _SYM_SIZE = Symbol("size")
            _SYM_JUSTIFY = Symbol("justify")
            _SYM_BOLD = Symbol("bold")
            _SYM_ITALIC = Symbol("italic")

            results = []
            for item in sch_data:
                if not (isinstance(item, list) and len(item) >= 2 and item[0] == _SYM_TEXT):
                    continue
                # item[1] is the text string
                text_val = item[1] if len(item) > 1 else ""

                pos_x = pos_y = angle = 0.0
                font_size = 1.27
                bold = italic = False
                justify = "left"
                uid = ""

                for part in item[2:]:
                    if not isinstance(part, list) or not part:
                        continue
                    tag = part[0]
                    if tag == _SYM_AT and len(part) >= 3:
                        pos_x = float(part[1])
                        pos_y = float(part[2])
                        angle = float(part[3]) if len(part) >= 4 else 0.0
                    elif tag == _SYM_UUID and len(part) >= 2:
                        uid = str(part[1])
                    elif tag == _SYM_EFFECTS:
                        for eff in part[1:]:
                            if not isinstance(eff, list) or not eff:
                                continue
                            if eff[0] == _SYM_FONT:
                                for fp in eff[1:]:
                                    if not isinstance(fp, list) or not fp:
                                        continue
                                    if fp[0] == _SYM_SIZE and len(fp) >= 2:
                                        font_size = float(fp[1])
                                    elif fp[0] == _SYM_BOLD and len(fp) >= 2:
                                        bold = str(fp[1]).lower() == "yes"
                                    elif fp[0] == _SYM_ITALIC and len(fp) >= 2:
                                        italic = str(fp[1]).lower() == "yes"
                            elif eff[0] == _SYM_JUSTIFY and len(eff) >= 2:
                                justify = str(eff[1])

                results.append(
                    {
                        "text": text_val,
                        "position": {"x": pos_x, "y": pos_y},
                        "angle": angle,
                        "font_size": font_size,
                        "bold": bold,
                        "italic": italic,
                        "justify": justify,
                        "uuid": uid,
                    }
                )
            return results
        except Exception as e:
            logger.error(f"Error listing texts: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return None

    @staticmethod
    def add_text(
        schematic_path: Path,
        text: str,
        position: List[float],
        angle: float = 0,
        font_size: float = 1.27,
        bold: bool = False,
        italic: bool = False,
        justify: str = "left",
    ) -> bool:
        """Add a free-form text annotation (SCH_TEXT) to a KiCad schematic."""
        try:
            # KiCad's parser rejects raw newlines inside quoted string literals;
            # the shared helper escapes them with backslashes and quotes.
            text_escaped = escape_sexpr_string(text)
            uid = str(uuid.uuid4())
            font_attrs = f"\n\t\t\t\t(size {font_size} {font_size})"
            if bold:
                font_attrs += "\n\t\t\t\t(bold yes)"
            if italic:
                font_attrs += "\n\t\t\t\t(italic yes)"
            text_sexp = (
                f'\t(text "{text_escaped}"\n'
                f"\t\t(exclude_from_sim no)\n"
                f"\t\t(at {position[0]} {position[1]} {angle})\n"
                f"\t\t(effects\n"
                f"\t\t\t(font{font_attrs}\n"
                f"\t\t\t)\n"
                f"\t\t\t(justify {justify} bottom)\n"
                f"\t\t)\n"
                f'\t\t(uuid "{uid}")\n'
                f"\t)\n"
            )
            _text_insert(schematic_path, text_sexp)
            logger.info(f"Added text '{text}' at {position}")
            return True
        except Exception as e:
            logger.error(f"Error adding text: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def add_hierarchical_label(
        schematic_path: Path,
        text: str,
        position: List[float],
        shape: str = "bidirectional",
        orientation: int = 0,
    ) -> bool:
        """Add a hierarchical label to a sub-sheet schematic."""
        try:
            label_text = _make_hierarchical_label_text(text, position, shape, orientation)
            _text_insert(schematic_path, label_text)
            logger.info(f"Added hierarchical_label '{text}' at {position} shape={shape}")
            return True
        except Exception as e:
            logger.error(f"Error adding hierarchical label: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return False

    @staticmethod
    def add_sheet_pin(
        content: str,
        sheet_name: str,
        pin_name: str,
        pin_type: str,
        position: List[float],
        orientation: int = 0,
    ) -> Tuple[str, bool]:
        """Insert a sheet pin into the named sheet block in the parent schematic.

        Scans by character, not by line: a (sheet block does not always start
        a line — sexpdata-written schematics keep several forms on one line,
        and files written by the pre-#298 sheet inserter have (sheet spliced
        mid-line — so a line-anchored search misses real sheets.

        Returns (modified_content, success).
        """
        # KiCad writes the property as "Sheetname"; add_hierarchical_sheet
        # wrote "Sheet name" (with a space) before #437. Match either. The
        # name is compared in its escaped form, as it appears in the file.
        sheetname_pattern = re.compile(
            r'\(property\s+"Sheet\s?name"\s+"' + re.escape(escape_sexpr_string(sheet_name)) + r'"'
        )

        # \b keeps (sheet_instances from matching ("_" is a word character).
        for match in re.finditer(r"\(sheet\b", content):
            start = match.start()
            end = match_paren(content, start)  # index of the block's closing ")"
            if end == -1:
                break  # unbalanced parens; nothing sane to do
            if not sheetname_pattern.search(content, start, end):
                continue

            pin_text = _make_sheet_pin_text(pin_name, pin_type, position, orientation)
            # Insert before the block's closing paren so the pin gets lines
            # of its own even when that paren does not start a line.
            line_start = content.rfind("\n", 0, end) + 1
            if content[line_start:end].strip():
                insertion = "\n" + pin_text.rstrip("\n") + "\n\t"
                at = end
            else:
                insertion = pin_text
                at = line_start
            logger.info(f"Added sheet pin '{pin_name}' to sheet '{sheet_name}'")
            return content[:at] + insertion + content[at:], True

        return content, False


if __name__ == "__main__":
    # Test wire creation
    import shutil
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent.parent))

    print("=" * 80)
    print("WIRE MANAGER TEST")
    print("=" * 80)

    # Create test schematic (cross-platform temp directory)
    test_path = Path(tempfile.gettempdir()) / "test_wire_manager.kicad_sch"
    template_path = Path(__file__).parent.parent / "templates" / "empty.kicad_sch"

    shutil.copy(template_path, test_path)
    print(f"\n✓ Created test schematic: {test_path}")

    # Test 1: Add simple wire
    print("\n[1/4] Testing simple wire creation...")
    success = WireManager.add_wire(test_path, [50.8, 50.8], [101.6, 50.8])
    print(f"  {'✓' if success else '✗'} Simple wire: {success}")

    # Test 2: Add orthogonal wire
    print("\n[2/4] Testing orthogonal wire...")
    path = WireManager.create_orthogonal_path([50.8, 60.96], [101.6, 88.9])
    print(f"  Orthogonal path: {path}")
    success = WireManager.add_polyline_wire(test_path, path)
    print(f"  {'✓' if success else '✗'} Polyline wire: {success}")

    # Test 3: Add label
    print("\n[3/4] Testing label creation...")
    success = WireManager.add_label(test_path, "VCC", [76.2, 50.8])
    print(f"  {'✓' if success else '✗'} Label: {success}")

    # Test 4: Add no-connect
    print("\n[4/4] Testing no-connect creation...")
    success = WireManager.add_no_connect(test_path, [127, 50.8])
    print(f"  {'✓' if success else '✗'} No-connect: {success}")

    # Verify with kicad-skip
    print("\n[Verification] Loading with kicad-skip...")
    try:
        from skip import Schematic

        sch = Schematic(str(test_path))
        wire_count = len(list(sch.wire)) if hasattr(sch, "wire") else 0
        print(f"  ✓ Loaded successfully")
        print(f"  ✓ Wire count: {wire_count}")
    except Exception as e:
        print(f"  ✗ Failed: {e}")

    print("\n" + "=" * 80)
    print(f"Test schematic saved: {test_path}")
    print("Open in KiCad to verify visual appearance!")
    print("=" * 80)
