"""
Routing-related command implementations for KiCAD interface
"""

import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pcbnew
from utils.board_items import delete_board_item
from utils.project_netclasses import load_project_net_classes, netclass_pattern_for_net
from utils.subprocess_flags import windows_no_console_flags

logger = logging.getLogger("kicad_interface")


# --- Length units for query results (#407) --------------------------------
#
# Millimetres per unit. Shared by the SWIG and IPC handlers of get_nets_list so
# both report statistics the same way.
LENGTH_UNITS_MM = {"mm": 1.0, "mil": 0.0254, "inch": 25.4}


def length_unit_error(unit: Any) -> Optional[Dict[str, Any]]:
    """Error payload for an unsupported unit, or None when the unit is valid."""
    if unit in LENGTH_UNITS_MM:
        return None
    return {
        "success": False,
        "message": "Invalid unit",
        "errorDetails": f"unit must be one of {sorted(LENGTH_UNITS_MM)}, got {unit!r}",
    }


def net_stats(
    tracks: List[Tuple[str, float]], vias: List[str], unit: str = "mm"
) -> Dict[str, Dict[str, Any]]:
    """Per-net track count, total track length and via count.

    ``tracks`` holds ``(net name, length in mm)`` pairs and ``vias`` holds net
    names. Lengths are returned in ``unit``.
    """
    stats: Dict[str, Dict[str, Any]] = {}

    def entry(net: str) -> Dict[str, Any]:
        return stats.setdefault(net, {"trackCount": 0, "trackLength": 0.0, "viaCount": 0})

    for net, length_mm in tracks:
        item = entry(net)
        item["trackCount"] += 1
        item["trackLength"] += length_mm
    for net in vias:
        entry(net)["viaCount"] += 1
    scale = LENGTH_UNITS_MM[unit]
    for item in stats.values():
        item["trackLength"] = round(item["trackLength"] / scale, 6)
    return stats


# --- add_via parameters (#407) ---------------------------------------------
#
# The zod schema sends ``position: {x, y, unit?}``, ``net`` and ``viaType``;
# the JSON-RPC schema sends ``x`` and ``y`` in mm, ``diameter``, ``drill`` and
# ``netName``. ``size`` is the older name for the diameter. Shared by the SWIG
# and IPC handlers so both accept the same calls.


def via_request(
    params: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Normalised add_via parameters, or an error payload.

    Returns ``(request, None)`` with the position in mm, or ``(None, error)``.
    ``diameter_mm`` and ``drill_mm`` are None when not given.
    """
    position = params.get("position")
    if isinstance(position, dict):
        x, y, unit = position.get("x"), position.get("y"), position.get("unit", "mm")
    else:
        x, y, unit = params.get("x"), params.get("y"), "mm"
    if x is None or y is None:
        return None, {
            "success": False,
            "message": "Missing position",
            "errorDetails": "position {x, y, unit?} (or x and y in mm) is required",
        }
    unit_error = length_unit_error(unit)
    if unit_error:
        return None, unit_error
    via_type = params.get("viaType", "through")
    if via_type != "through":
        # Blind, buried and micro vias need a layer pair that neither schema
        # declares; refuse them rather than silently adding a through via.
        return None, {
            "success": False,
            "message": "Unsupported via type",
            "errorDetails": f"only through vias can be added, got viaType {via_type!r}",
        }
    scale = LENGTH_UNITS_MM[unit]
    return {
        "x": x,
        "y": y,
        "unit": unit,
        "x_mm": x * scale,
        "y_mm": y * scale,
        "diameter_mm": params.get("diameter", params.get("size")),
        "drill_mm": params.get("drill"),
        "net": params.get("net") or params.get("netName"),
    }, None


# --- Net class project-file persistence (KiCad 7+) ------------------------
#
# Net class *definitions* live in the project file (``<project>.kicad_pro`` ->
# ``net_settings``), not in the ``.kicad_pcb`` board file, since KiCad 7. The
# SWIG board save only writes ``.kicad_pcb``, so a NETCLASS created on the
# in-memory board never survives a reload on its own (issue #185). These
# helpers write the class definition straight into the project JSON, which is
# what KiCad reads on open. Values are millimetres (the
# ``.kicad_pro`` unit). They are pure module functions so they can be unit
# tested without a live KiCad / SWIG round-trip.

# net_settings.classes numeric fields this tool can set (millimetres). The
# caller passes values already keyed by these names, so the persisted class
# cannot drift from differing request-key spellings (e.g. traceWidth).
_NETCLASS_NUMERIC_FIELDS = (
    "clearance",
    "track_width",
    "via_diameter",
    "via_drill",
    "microvia_diameter",
    "microvia_drill",
    "diff_pair_width",
    "diff_pair_gap",
)

# Fallback field set (KiCad 10 defaults) used only when the project has no
# "Default" class to clone the shape from.
_DEFAULT_NETCLASS_TEMPLATE = {
    "bus_width": 12,
    "clearance": 0.2,
    "diff_pair_gap": 0.25,
    "diff_pair_via_gap": 0.25,
    "diff_pair_width": 0.2,
    "line_style": 0,
    "microvia_diameter": 0.3,
    "microvia_drill": 0.1,
    "pcb_color": "rgba(0, 0, 0, 0.000)",
    "priority": 0,
    "schematic_color": "rgba(0, 0, 0, 0.000)",
    "track_width": 0.2,
    "tuning_profile": "",
    "via_diameter": 0.6,
    "via_drill": 0.3,
    "wire_width": 6,
}


def apply_netclass_to_project_settings(
    data: Dict[str, Any], name: str, props: Dict[str, Any]
) -> Dict[str, Any]:
    """Insert or update a net class *definition* in a parsed ``.kicad_pro`` dict.
    Pure: mutates and returns ``data``; performs no I/O.

    Net class definitions live in the project file's ``net_settings.classes`` on
    KiCad 7+. ``props`` is keyed by ``net_settings.classes`` field names
    (``clearance``/``track_width``/...) in millimetres; the caller normalizes the
    request keys so the persisted class never diverges from the live board. A
    new class is cloned from the project's ``Default`` class (falling back to a
    built-in template) so it carries KiCad's full field set.
    """
    net_settings = data.setdefault("net_settings", {})
    classes = net_settings.setdefault("classes", [])

    cls = next((c for c in classes if c.get("name") == name), None)
    if cls is None:
        template = next((c for c in classes if c.get("name") == "Default"), None)
        cls = dict(template) if template else dict(_DEFAULT_NETCLASS_TEMPLATE)
        cls["name"] = name
        cls["priority"] = 0  # custom classes; the Default class keeps its own priority
        classes.append(cls)

    for key in _NETCLASS_NUMERIC_FIELDS:
        value = props.get(key)
        if value is not None:
            cls[key] = float(value)

    return data


def persist_netclass_to_project(
    pro_path: Optional[str], name: str, props: Dict[str, Any]
) -> Dict[str, Any]:
    """Read/modify/write ``pro_path`` so the net class definition survives a
    reload (KiCad 7+ keeps it in the project file, not the board).

    Returns ``{"persisted": bool, "projectFile"?: str, "warning"?: str}``. Never
    raises: a persistence failure is reported, not fatal, so the in-memory net
    class still stands. The write is atomic (temp file + ``os.replace``) so a
    crash mid-write cannot corrupt the project file.
    """
    if not pro_path or not os.path.exists(pro_path):
        return {
            "persisted": False,
            "warning": "no .kicad_pro project file found; net class set in memory "
            "only and will not persist across a reload",
        }
    try:
        with open(pro_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        apply_netclass_to_project_settings(data, name, props)

        directory = os.path.dirname(pro_path) or "."
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".netclass-", suffix=".kicad_pro")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp_path, pro_path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        return {"persisted": True, "projectFile": pro_path}
    except Exception as exc:  # report, never fail the command on a persistence error
        return {
            "persisted": False,
            "warning": f"could not persist net class to {pro_path}: {exc}",
        }


def apply_net_assignment_to_project_settings(
    data: Dict[str, Any], net_name: str, class_name: str
) -> Dict[str, Any]:
    """Insert or update a net's netclass assignment in a parsed ``.kicad_pro`` dict.
    Pure: mutates and returns ``data``; performs no I/O.

    Explicit per-net assignments live in ``net_settings.netclass_assignments``
    on KiCad 9+ (net name -> list of class names). A net keeps only the most
    recent assignment here — composite/multi-class membership is not modeled.

    Note the key is present-but-null in a freshly written project: KiCad emits
    ``"netclass_assignments": null`` when there are no assignments (see
    ``utils/kicad_project.py``, captured from real pcbnew output). ``setdefault``
    would hand back that ``None`` rather than replacing it, so the key has to be
    normalized to a dict explicitly — otherwise assignment raises ``TypeError``
    on every real project file.
    """
    net_settings = data.setdefault("net_settings", {})
    if not isinstance(net_settings, dict):
        net_settings = {}
        data["net_settings"] = net_settings
    assignments = net_settings.get("netclass_assignments")
    if not isinstance(assignments, dict):
        assignments = {}
        net_settings["netclass_assignments"] = assignments
    assignments[net_name] = [class_name]
    # The durable record is an exact-name entry in netclass_patterns. KiCad treats
    # netclass_assignments as DERIVED from the schematic's net-class directives and
    # rewrites it on Update PCB from Schematic: on a schematic with no directives a
    # sync (sync_schematic_to_board) leaves it empty and every assignment made here
    # is silently lost. The user-defined patterns survive a sync. Seen on a real
    # 6-layer HV board: 21 voltage-class assignments dropped, every clearance rule
    # keyed on those classes stopped matching, and DRC still passed.
    #
    # The pattern is the name made literal for KiCad (see netclass_pattern_for_net): KiCad reads
    # a pattern as a regular expression, so the raw name would also capture other
    # nets. A re-assignment updates the net's entry in place; an entry holding the
    # raw name (what an earlier build of this code wrote) is the same net's record
    # and is rewritten to the escaped form rather than left beside it.
    pattern = netclass_pattern_for_net(net_name)
    patterns = net_settings.get("netclass_patterns")
    if not isinstance(patterns, list):
        patterns = []
        net_settings["netclass_patterns"] = patterns
    for entry in patterns:
        if isinstance(entry, dict) and entry.get("pattern") in (
            pattern,
            net_name,
            re.escape(net_name),  # what this tool wrote before the KiCad-literal form
        ):
            entry["pattern"] = pattern
            entry["netclass"] = class_name
            break
    else:
        patterns.append({"netclass": class_name, "pattern": pattern})
    return data


def _project_file_for(board: Any) -> Optional[str]:
    """The ``.kicad_pro`` next to *board*'s file, or None."""
    try:
        board_path = board.GetFileName()
    except Exception:
        return None
    if board_path and board_path.endswith(".kicad_pcb"):
        return str(Path(board_path).with_suffix(".kicad_pro"))
    return None


def resolve_board_net_name(nets_map: Any, name: str) -> Optional[str]:
    """Board net name for ``name``: the exact name, else the root-sheet local net.

    A local label on the root sheet (batch_connect's default labelType) gives
    the net "/NAME" on the board, so a caller passing "NAME" means "/NAME".
    """
    if nets_map.has_key(name):
        return name
    if not name.startswith("/") and nets_map.has_key("/" + name):
        return "/" + name
    return None


def set_net_class_in_memory(net: Any, netclass: Any) -> None:
    """Put *net* in *netclass* on the live board.

    KiCad 8, 9 and 10 call the setter ``SetNetClass``; ``SetClass`` is the
    KiCad 6/7 name. Calling ``SetClass`` on a current build raises
    AttributeError, which used to abort net-class work after the class itself
    had been set up.
    """
    setter = getattr(net, "SetNetClass", None) or getattr(net, "SetClass", None)
    if setter is None:
        raise AttributeError("NETINFO_ITEM has neither SetNetClass nor SetClass")
    setter(netclass)


def _board_net_settings(board: Any) -> Any:
    """The board's in-memory NET_SETTINGS (KiCad 8+), or None."""
    try:
        return board.GetDesignSettings().m_NetSettings
    except Exception:
        return None


def register_netclass_in_project_settings(board: Any, name: str, netclass: Any) -> Optional[str]:
    """Add *netclass* to the board's in-memory project net settings.

    On KiCad 9, ``pcbnew.SaveBoard`` rewrites the ``.kicad_pro`` from these
    in-memory settings, so a class written only to the file is erased by the
    next board save. KiCad 10 leaves the file alone, which is why the file write
    stays. Returns a warning, or None.
    """
    settings = _board_net_settings(board)
    if settings is None or not hasattr(settings, "SetNetclass"):
        return None
    try:
        settings.SetNetclass(name, netclass)
    except Exception as exc:
        return f"in-memory project net class registration failed: {exc}"
    return None


def _project_file_patterns(pro_path: Optional[str]) -> Optional[List[Tuple[str, str]]]:
    """The ``netclass_patterns`` entries the project file holds, as
    ``(pattern, class)``. None when there is no readable project file.

    ``netclass_assignments`` is left out on purpose. KiCad derives those
    entries from the schematic's net-class directives, and on KiCad 9 the next
    ``SaveBoard`` writes every in-memory pattern back to ``netclass_patterns``:
    pushed in as patterns, a directive-derived membership became a permanent
    pattern that outlived its directive (checked on 9.0.9; 10.0.8 leaves the
    file alone on save)."""
    try:
        loaded = load_project_net_classes(pro_path)
    except ValueError:
        return None
    if loaded is None:
        return None
    patterns: List[Tuple[str, str]] = []
    for pattern, class_name in loaded["patterns"]:
        if (pattern, class_name) not in patterns:
            patterns.append((pattern, class_name))
    return patterns


# Worded so it holds whether or not the project-file write succeeded: the callers add it
# in both cases, and their reply reports the file write separately.
KICAD8_MEMBERSHIP_WARNING = (
    "KiCad 8: the next board save rewrites the project file from memory, which this server "
    "cannot reach on KiCad 8, and drops this net class membership. Assign the class in "
    "KiCad's Board Setup, or use KiCad 9 or later."
)


def register_membership_in_project_settings(
    board: Any, net_name: str, class_name: str, pro_path: Optional[str] = None
) -> Optional[str]:
    """``register_memberships_in_project_settings`` for one net."""
    return register_memberships_in_project_settings(board, [net_name], class_name, pro_path)


def register_memberships_in_project_settings(
    board: Any, net_names: List[str], class_name: str, pro_path: Optional[str] = None
) -> Optional[str]:
    """Record that each of *net_names* belongs to *class_name* in the in-memory
    net settings. Call it after the project file has been written.

    Same reason as ``register_netclass_in_project_settings``. Python can't call
    the label-assignment setter (SWIG doesn't wrap its ``std::set`` argument),
    so membership goes in as a pattern assignment on the escaped net name
    (``netclass_pattern_for_net``: KiCad reads a pattern as a regular
    expression, so a raw ``D+`` would also claim ``D`` and ``DD``).

    ``SetNetclassPatternAssignment`` appends, so assigning a net to A and then
    to B would leave it in the composite class ``A,B`` with A's clearance
    winning; on KiCad 9 the next save writes both into the project. Python
    can't read the list back either (``GetNetclassPatternAssignments`` is an
    opaque SWIG object), so the list is rebuilt from the project file, which
    the writer keeps at one entry per net: cleared, then every pattern the
    file holds is set again. Without a project file the nets' patterns are
    appended. A label assignment loaded from the project for the net (the
    old class, from a schematic directive) is cleared first. Returns a
    warning, or None.
    """
    settings = _board_net_settings(board)
    if settings is None:
        return None
    if not hasattr(settings, "SetNetclassPatternAssignment"):
        # KiCad 8: no pattern API from Python, and SaveBoard rewrites the .kicad_pro from the
        # in-memory NET_SETTINGS, so the membership just written to the file does not survive it.
        return KICAD8_MEMBERSHIP_WARNING

    try:
        if hasattr(settings, "ClearNetclassLabelAssignment"):
            for net_name in net_names:
                settings.ClearNetclassLabelAssignment(net_name)
        wanted = [(netclass_pattern_for_net(net_name), class_name) for net_name in net_names]
        file_patterns = _project_file_patterns(pro_path)
        if file_patterns is not None and hasattr(settings, "ClearNetclassPatternAssignments"):
            settings.ClearNetclassPatternAssignments()
            patterns = file_patterns
            for entry in wanted:
                if entry not in patterns:
                    patterns.append(entry)
        else:
            patterns = wanted
        for pattern, pattern_class in patterns:
            settings.SetNetclassPatternAssignment(pattern, pattern_class)
        if hasattr(settings, "ClearAllCaches"):
            settings.ClearAllCaches()
    except Exception as exc:
        return f"in-memory project net class assignment failed: {exc}"
    return None


def persist_net_assignment_to_project(
    pro_path: Optional[str], net_name: str, class_name: str
) -> Dict[str, Any]:
    """Read/modify/write ``pro_path`` so a net's class assignment survives a
    reload (KiCad 7+ keeps net-to-class membership in the project file, not
    the board).

    Returns ``{"persisted": bool, "projectFile"?: str, "warning"?: str}``. Never
    raises: a persistence failure is reported, not fatal, so the in-memory
    assignment still stands. The write is atomic (temp file + ``os.replace``)
    so a crash mid-write cannot corrupt the project file.
    """
    return persist_net_assignments_to_project(pro_path, [net_name], class_name)


def persist_net_assignments_to_project(
    pro_path: Optional[str], net_names: List[str], class_name: str
) -> Dict[str, Any]:
    """``persist_net_assignment_to_project`` for several nets in one write."""
    if not pro_path or not os.path.exists(pro_path):
        return {
            "persisted": False,
            "warning": "no .kicad_pro project file found; net class assignment set "
            "in memory only and will not persist across a reload",
        }
    try:
        with open(pro_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        for net_name in net_names:
            apply_net_assignment_to_project_settings(data, net_name, class_name)

        directory = os.path.dirname(pro_path) or "."
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".netassign-", suffix=".kicad_pro")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp_path, pro_path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        return {"persisted": True, "projectFile": pro_path}
    except Exception as exc:  # report, never fail the command on a persistence error
        return {
            "persisted": False,
            "warning": f"could not persist net class assignment to {pro_path}: {exc}",
        }


# --- Net color project-file persistence (KiCad 7+) -------------------------
#
# An individual net's display color (the "Net colors" panel in the PCB
# editor) lives only in ``<project>.kicad_pro`` -> ``net_settings.net_colors``,
# a flat ``{net_name: "rgb(r, g, b)"}`` map. Unlike net class membership,
# there is no SWIG mirror to keep in sync: ``NETINFO_ITEM`` (pcbnew.py) has no
# color getter/setter at all, so this is pure JSON I/O, same persistence
# shape as ``apply_net_assignment_to_project_settings`` above. A net with no
# entry in the map simply uses its automatic/class color, which is why
# clearing an override means deleting the key rather than writing a sentinel.

_HEX_COLOR_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")


def _hex_to_kicad_rgb(color: str) -> str:
    """Convert a ``#RRGGBB`` / ``RRGGBB`` hex string to KiCad's
    ``"rgb(r, g, b)"`` net_colors format. Raises ValueError on anything else.
    """
    match = _HEX_COLOR_RE.match(color.strip())
    if not match:
        raise ValueError(f"'{color}' is not a valid hex color (expected '#RRGGBB')")
    hex_digits = match.group(1)
    r = int(hex_digits[0:2], 16)
    g = int(hex_digits[2:4], 16)
    b = int(hex_digits[4:6], 16)
    return f"rgb({r}, {g}, {b})"


def apply_net_color_to_project_settings(
    data: Dict[str, Any], net_name: str, kicad_rgb: Optional[str]
) -> Dict[str, Any]:
    """Insert, update, or clear a net's color override in a parsed
    ``.kicad_pro`` dict. Pure: mutates and returns ``data``; performs no I/O.

    ``kicad_rgb=None`` clears the override (removes the key), reverting the
    net to its automatic/class color — mirroring the native "Clear color"
    action. Same present-but-null defensiveness as
    ``apply_net_assignment_to_project_settings``: a fresh project can have
    ``"net_colors": null``.
    """
    net_settings = data.setdefault("net_settings", {})
    if not isinstance(net_settings, dict):
        net_settings = {}
        data["net_settings"] = net_settings
    net_colors = net_settings.get("net_colors")
    if not isinstance(net_colors, dict):
        net_colors = {}
        net_settings["net_colors"] = net_colors
    if kicad_rgb is None:
        net_colors.pop(net_name, None)
    else:
        net_colors[net_name] = kicad_rgb
    return data


def persist_net_color_to_project(
    pro_path: Optional[str], net_name: str, kicad_rgb: Optional[str]
) -> Dict[str, Any]:
    """Read/modify/write ``pro_path`` so a net's color override survives a
    reload. Returns ``{"persisted": bool, "projectFile"?: str, "warning"?: str}``.
    Never raises. The write is atomic (temp file + ``os.replace``).
    """
    if not pro_path or not os.path.exists(pro_path):
        return {
            "persisted": False,
            "warning": "no .kicad_pro project file found; net color not persisted",
        }
    try:
        with open(pro_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        apply_net_color_to_project_settings(data, net_name, kicad_rgb)

        directory = os.path.dirname(pro_path) or "."
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".netcolor-", suffix=".kicad_pro")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp_path, pro_path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        return {"persisted": True, "projectFile": pro_path}
    except Exception as exc:  # report, never fail the command on a persistence error
        return {
            "persisted": False,
            "warning": f"could not persist net color to {pro_path}: {exc}",
        }


class RoutingCommands:
    """Handles routing-related KiCAD operations"""

    def __init__(self, board: Optional[pcbnew.BOARD] = None):
        """Initialize with optional board instance"""
        self.board = board

    def add_net(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a new net to the PCB"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            name = params.get("name")
            # The zod schema declares `netClass`; `class` is the historical key the
            # JSON-RPC schema used, kept so existing callers keep working.
            net_class = params.get("netClass") or params.get("class")

            if not name:
                return {
                    "success": False,
                    "message": "Missing net name",
                    "errorDetails": "name parameter is required",
                }

            # Create new net
            netinfo = self.board.GetNetInfo()
            nets_map = netinfo.NetsByName()
            if nets_map.has_key(name):
                net = nets_map[name]
            else:
                net = pcbnew.NETINFO_ITEM(self.board, name)
                self.board.Add(net)

            # Set net class if provided — defensive against KiCad 6/7 vs KiCad 9/10 API.
            if net_class:
                net_classes = self.board.GetNetClasses()
                resolved = None
                if hasattr(net_classes, "Find"):
                    resolved = net_classes.Find(net_class)
                else:
                    try:
                        if net_class in net_classes:
                            resolved = net_classes[net_class]
                    except Exception:
                        resolved = None

            # Report the class only where it actually landed: on the live board,
            # in the project file (which is what survives a reload), or neither.
            warnings: List[str] = []
            assigned_class = "Default"
            class_persisted = False
            if net_class:
                if resolved is None:
                    warnings.append(
                        f"net class '{net_class}' does not exist; the net was added "
                        "without it (create it with create_netclass first)"
                    )
                else:
                    try:
                        set_net_class_in_memory(net, resolved)
                        assigned_class = net_class
                    except Exception as exc:
                        warnings.append(f"in-memory net class assignment failed: {exc}")
                    net_pro_path = _project_file_for(self.board)
                    persist = persist_net_assignment_to_project(net_pro_path, name, net_class)
                    warning = register_membership_in_project_settings(
                        self.board, name, net_class, net_pro_path
                    )
                    if warning:
                        warnings.append(warning)
                    class_persisted = bool(persist.get("persisted"))
                    if class_persisted:
                        assigned_class = net_class
                    elif persist.get("warning"):
                        warnings.append(persist["warning"])

            result: Dict[str, Any] = {
                "success": True,
                "message": f"Added net: {name}",
                "net": {
                    "name": name,
                    "class": assigned_class,
                    "netcode": net.GetNetCode(),
                },
            }
            if net_class:
                result["classPersisted"] = class_persisted
            if warnings:
                result["warning"] = "; ".join(warnings)
            return result

        except Exception as e:
            logger.error(f"Error adding net: {str(e)}")
            return {
                "success": False,
                "message": "Failed to add net",
                "errorDetails": str(e),
            }

    def route_pad_to_pad(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Route a trace directly from one component pad to another.

        Looks up pad positions automatically, then creates a trace.
        Convenience wrapper around route_trace that eliminates the need
        for separate get_pad_position calls.
        """
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            from_ref = params.get("fromRef")
            from_pad = str(params.get("fromPad", ""))
            to_ref = params.get("toRef")
            to_pad = str(params.get("toPad", ""))
            layer = params.get("layer", "F.Cu")
            width = params.get("width")
            net = params.get("net")  # optional override

            if not from_ref or not from_pad or not to_ref or not to_pad:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "fromRef, fromPad, toRef, toPad are all required",
                }

            scale = 1000000  # nm to mm

            # Find pads
            footprints = {fp.GetReference(): fp for fp in self.board.GetFootprints()}

            for ref in [from_ref, to_ref]:
                if ref not in footprints:
                    return {
                        "success": False,
                        "message": f"Component not found: {ref}",
                        "errorDetails": f"'{ref}' does not exist on the board",
                    }

            def find_pad(ref: str, pad_num: str) -> Any:
                fp = footprints[ref]
                for pad in fp.Pads():
                    if pad.GetNumber() == pad_num:
                        return pad
                return None

            start_pad = find_pad(from_ref, from_pad)
            end_pad = find_pad(to_ref, to_pad)

            if not start_pad:
                return {
                    "success": False,
                    "message": f"Pad not found: {from_ref} pad {from_pad}",
                    "errorDetails": f"Check pad number for {from_ref}",
                }
            if not end_pad:
                return {
                    "success": False,
                    "message": f"Pad not found: {to_ref} pad {to_pad}",
                    "errorDetails": f"Check pad number for {to_ref}",
                }

            start_pos = start_pad.GetPosition()
            end_pos = end_pad.GetPosition()

            # Use net from start pad if not overridden
            if not net:
                net = start_pad.GetNetname() or end_pad.GetNetname() or ""

            # Detect if pads are on different copper layers → need via.
            # SMD pad.GetLayer() reports F.Cu even on flipped B.Cu footprints in
            # KiCAD 9 SWIG. Use footprint.GetLayer() instead — it always reflects
            # the actual placed layer after Flip().
            fp_start = footprints[from_ref]
            fp_end = footprints[to_ref]
            # Compare layer IDs: the board may have renamed its copper layers
            # (e.g. "top_layer"), so their names need not be "F.Cu" / "B.Cu".
            start_id = fp_start.GetLayer()
            end_id = fp_end.GetLayer()
            start_layer = self.board.GetLayerName(start_id)
            end_layer = self.board.GetLayerName(end_id)
            needs_via = {start_id, end_id} == {pcbnew.F_Cu, pcbnew.B_Cu}

            if needs_via:
                # Place via directly below the start pad (same X).
                # Using the geometric midpoint X causes all vias to stack at
                # the same X when pads are back-to-back mirrored (e.g. J1/J2
                # on F.Cu/B.Cu): midpoint is always the board center.
                via_x = start_pos.x / scale
                via_y = (start_pos.y + end_pos.y) / 2 / scale

                # Trace on start layer: start_pad → via
                r1 = self.route_trace(
                    {
                        "start": {"x": start_pos.x / scale, "y": start_pos.y / scale, "unit": "mm"},
                        "end": {"x": via_x, "y": via_y, "unit": "mm"},
                        "layer": start_layer,
                        "width": width,
                        "net": net,
                    }
                )
                # Via connecting both layers
                self.add_via(
                    {
                        "position": {"x": via_x, "y": via_y, "unit": "mm"},
                        "net": net,
                        "from_layer": start_layer,
                        "to_layer": end_layer,
                    }
                )
                # Trace on end layer: via → end_pad
                r2 = self.route_trace(
                    {
                        "start": {"x": via_x, "y": via_y, "unit": "mm"},
                        "end": {"x": end_pos.x / scale, "y": end_pos.y / scale, "unit": "mm"},
                        "layer": end_layer,
                        "width": width,
                        "net": net,
                    }
                )
                success = r1.get("success") and r2.get("success")
                result = {
                    "success": success,
                    "message": f"Routed {from_ref}.{from_pad} → via → {to_ref}.{to_pad} (net: {net}, via at {via_x:.2f},{via_y:.2f})",
                    "via_added": True,
                    "via_position": {"x": via_x, "y": via_y},
                }
            else:
                # Same layer — direct trace
                result = self.route_trace(
                    {
                        "start": {"x": start_pos.x / scale, "y": start_pos.y / scale, "unit": "mm"},
                        "end": {"x": end_pos.x / scale, "y": end_pos.y / scale, "unit": "mm"},
                        "layer": layer if layer else start_layer,
                        "width": width,
                        "net": net,
                    }
                )

            if result.get("success"):
                result["fromPad"] = {
                    "ref": from_ref,
                    "pad": from_pad,
                    "x": start_pos.x / scale,
                    "y": start_pos.y / scale,
                }
                result["toPad"] = {
                    "ref": to_ref,
                    "pad": to_pad,
                    "x": end_pos.x / scale,
                    "y": end_pos.y / scale,
                }

            return result

        except Exception as e:
            logger.error(f"Error in route_pad_to_pad: {str(e)}")
            return {
                "success": False,
                "message": "Failed to route pad to pad",
                "errorDetails": str(e),
            }

    def route_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Route a trace between two points or pads"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            start = params.get("start")
            end = params.get("end")
            layer = params.get("layer", "F.Cu")
            width = params.get("width")
            net = params.get("net")
            via = params.get("via", False)

            if not start or not end:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "start and end points are required",
                }

            # Get layer ID
            layer_id = self.board.GetLayerID(layer)
            if layer_id < 0:
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' does not exist",
                }
            if not self.board.IsLayerEnabled(layer_id):
                # GetLayerID knows every layer KiCad supports, In30.Cu included;
                # only the enabled ones exist on this board.
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' is not enabled on this board",
                }

            # Get start point
            start_point = self._get_point(start)
            end_point = self._get_point(end)

            # Create track segment
            track = pcbnew.PCB_TRACK(self.board)
            track.SetStart(start_point)
            track.SetEnd(end_point)
            track.SetLayer(layer_id)

            # Set width (default to board's current track width)
            if width:
                track.SetWidth(int(width * 1000000))  # Convert mm to nm
            else:
                track.SetWidth(self.board.GetDesignSettings().GetCurrentTrackWidth())

            # Set net if provided
            if net:
                netinfo = self.board.GetNetInfo()
                nets_map = netinfo.NetsByName()
                if nets_map.has_key(net):
                    net_obj = nets_map[net]
                    track.SetNet(net_obj)

            # Add track to board
            self.board.Add(track)

            # Add via if requested and net is specified
            if via and net:
                via_point = end_point
                self.add_via(
                    {
                        "position": {
                            "x": via_point.x / 1000000,
                            "y": via_point.y / 1000000,
                            "unit": "mm",
                        },
                        "net": net,
                    }
                )

            return {
                "success": True,
                "message": "Added trace",
                "trace": {
                    "start": {
                        "x": start_point.x / 1000000,
                        "y": start_point.y / 1000000,
                        "unit": "mm",
                    },
                    "end": {
                        "x": end_point.x / 1000000,
                        "y": end_point.y / 1000000,
                        "unit": "mm",
                    },
                    "layer": layer,
                    "width": track.GetWidth() / 1000000,
                    "net": net,
                },
            }

        except Exception as e:
            logger.error(f"Error routing trace: {str(e)}")
            return {
                "success": False,
                "message": "Failed to route trace",
                "errorDetails": str(e),
            }

    def route_arc_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Route a copper arc trace from start/mid/end points."""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            start = params.get("start")
            mid = params.get("mid")
            end = params.get("end")
            layer = params.get("layer", "F.Cu")
            width = params.get("width")
            net = params.get("net")

            if not start or not mid or not end:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "start, mid and end points are required",
                }

            layer_id = self.board.GetLayerID(layer)
            if layer_id < 0:
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' does not exist",
                }
            if not self.board.IsLayerEnabled(layer_id):
                # GetLayerID knows every layer KiCad supports, In30.Cu included;
                # only the enabled ones exist on this board.
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' is not enabled on this board",
                }

            start_point = self._get_point(start)
            mid_point = self._get_point(mid)
            end_point = self._get_point(end)

            arc = pcbnew.PCB_ARC(self.board)
            arc.SetStart(start_point)
            arc.SetMid(mid_point)
            arc.SetEnd(end_point)
            arc.SetLayer(layer_id)

            if width:
                arc.SetWidth(int(width * 1000000))
            else:
                arc.SetWidth(self.board.GetDesignSettings().GetCurrentTrackWidth())

            if net:
                netinfo = self.board.GetNetInfo()
                nets_map = netinfo.NetsByName()
                if nets_map.has_key(net):
                    arc.SetNet(nets_map[net])

            self.board.Add(arc)

            return {
                "success": True,
                "message": "Added arc trace",
                "arc": {
                    "start": {
                        "x": start_point.x / 1000000,
                        "y": start_point.y / 1000000,
                        "unit": "mm",
                    },
                    "mid": {"x": mid_point.x / 1000000, "y": mid_point.y / 1000000, "unit": "mm"},
                    "end": {"x": end_point.x / 1000000, "y": end_point.y / 1000000, "unit": "mm"},
                    "layer": layer,
                    "width": arc.GetWidth() / 1000000,
                    "net": net,
                },
            }
        except Exception as e:
            logger.error(f"Error routing arc trace: {str(e)}")
            return {
                "success": False,
                "message": "Failed to route arc trace",
                "errorDetails": str(e),
            }

    def add_via(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a via at the specified location"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            request, error = via_request(params)
            if error:
                return error
            size = request["diameter_mm"]
            drill = request["drill_mm"]
            net = request["net"]
            from_layer = params.get("from_layer", "F.Cu")
            to_layer = params.get("to_layer", "B.Cu")

            net_obj = None
            if net:
                nets_map = self.board.GetNetInfo().NetsByName()
                if not nets_map.has_key(net):
                    return {
                        "success": False,
                        "message": "Net not found",
                        "errorDetails": f"no net named {net!r} on the board",
                    }
                net_obj = nets_map[net]

            # Create via
            via = pcbnew.PCB_VIA(self.board)
            x_nm = int(round(request["x_mm"] * 1e6))
            y_nm = int(round(request["y_mm"] * 1e6))
            via.SetPosition(pcbnew.VECTOR2I(x_nm, y_nm))

            # Set size and drill (default to board's current via settings)
            design_settings = self.board.GetDesignSettings()
            via.SetWidth(int(size * 1000000) if size else design_settings.GetCurrentViaSize())
            via.SetDrill(int(drill * 1000000) if drill else design_settings.GetCurrentViaDrill())

            # Set layers
            from_id = self.board.GetLayerID(from_layer)
            to_id = self.board.GetLayerID(to_layer)
            if from_id < 0 or to_id < 0:
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": "Specified layers do not exist",
                }
            via.SetLayerPair(from_id, to_id)

            if net_obj is not None:
                via.SetNet(net_obj)

            # A via placed on its own is a free via, as KiCad's own "Add Free-Standing Via"
            # makes it. A non-free via takes its net from the copper it touches when the
            # board is saved: inside another net's zone, with no path to a pad of its own
            # net yet, it was written to the file on the zone's net, so the via the reply
            # described was not the via on the board.
            if hasattr(via, "SetIsFree"):
                via.SetIsFree(True)

            # Add via to board
            self.board.Add(via)

            return {
                "success": True,
                "message": "Added via",
                "via": {
                    "position": {
                        "x": request["x"],
                        "y": request["y"],
                        "unit": request["unit"],
                    },
                    "size": _via_front_width(via) / 1000000,
                    "drill": via.GetDrill() / 1000000,
                    "from_layer": from_layer,
                    "to_layer": to_layer,
                    "net": via.GetNetname(),
                },
            }

        except Exception as e:
            logger.error(f"Error adding via: {str(e)}")
            return {
                "success": False,
                "message": "Failed to add via",
                "errorDetails": str(e),
            }

    def delete_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Delete a trace from the PCB"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            trace_uuid = params.get("traceUuid")
            position = params.get("position")
            net_name = params.get("net")
            layer = params.get("layer")
            include_vias = params.get("includeVias", False)

            if not trace_uuid and not position and not net_name:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "One of traceUuid, position, or net must be provided",
                }

            # Delete by net name (bulk delete), use "*" to delete all tracks
            if net_name:
                tracks_to_remove = []
                for track in list(self.board.Tracks()):
                    if net_name != "*" and track.GetNetname() != net_name:
                        continue

                    # Skip vias if not requested
                    is_via = track.Type() == pcbnew.PCB_VIA_T
                    if is_via and not include_vias:
                        continue

                    # Filter by layer if specified (only for non-vias)
                    if layer and not is_via:
                        layer_id = self.board.GetLayerID(layer)
                        if track.GetLayer() != layer_id:
                            continue

                    tracks_to_remove.append(track)

                deleted_count = len(tracks_to_remove)
                for track in tracks_to_remove:
                    delete_board_item(self.board, track)
                tracks_to_remove.clear()
                self.board.SetModified()

                return {
                    "success": True,
                    "message": f"Deleted {deleted_count} traces on net '{net_name}'",
                    "deletedCount": deleted_count,
                }

            # Find track by UUID
            if trace_uuid:
                track = None
                for item in list(self.board.Tracks()):
                    if item.m_Uuid.AsString() == trace_uuid:
                        track = item
                        break

                if not track:
                    return {
                        "success": False,
                        "message": "Track not found",
                        "errorDetails": f"Could not find track with UUID: {trace_uuid}",
                    }

                delete_board_item(self.board, track)
                track = None
                self.board.SetModified()
                return {"success": True, "message": f"Deleted track: {trace_uuid}"}

            # No valid parameters provided
            if not position:
                return {
                    "success": False,
                    "message": "No valid search parameter provided",
                    "errorDetails": "Provide traceUuid, position, or net parameter",
                }

            # Find track by position
            if position:
                scale = (
                    1000000
                    if position["unit"] == "mm"
                    else (25400 if position["unit"] == "mil" else 25400000)
                )  # mm, mil, or inch to nm
                x_nm = int(position["x"] * scale)
                y_nm = int(position["y"] * scale)
                point = pcbnew.VECTOR2I(x_nm, y_nm)

                # Find closest track
                closest_track = None
                min_distance = float("inf")
                for track in list(self.board.Tracks()):
                    dist = self._point_to_track_distance(point, track)
                    if dist < min_distance:
                        min_distance = dist
                        closest_track = track

                if closest_track and min_distance < 1000000:  # Within 1mm
                    delete_board_item(self.board, closest_track)
                    closest_track = None
                    self.board.SetModified()
                    return {
                        "success": True,
                        "message": "Deleted track at specified position",
                    }
                else:
                    return {
                        "success": False,
                        "message": "No track found",
                        "errorDetails": "No track found near specified position",
                    }

        except Exception as e:
            logger.error(f"Error deleting trace: {str(e)}")
            return {
                "success": False,
                "message": "Failed to delete trace",
                "errorDetails": str(e),
            }
        return {
            "success": False,
            "message": "No action taken",
            "errorDetails": "No matching trace found for given parameters",
        }

    def get_nets_list(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get a list of all nets in the PCB.

        With ``includeStats`` each net also carries ``stats`` (track count,
        total track length in ``unit``, via count). Both parameters are
        declared by the zod schema and used to be ignored (#407).
        """
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            include_stats = bool(params.get("includeStats", False))
            unit = params.get("unit") or "mm"
            unit_error = length_unit_error(unit)
            if unit_error:
                return unit_error

            nets = []
            netinfo = self.board.GetNetInfo()
            for net_code in range(netinfo.GetNetCount()):
                net = netinfo.GetNetItem(net_code)
                if net:
                    nets.append(
                        {
                            "name": net.GetNetname(),
                            "code": net.GetNetCode(),
                            "class": net.GetNetClassName(),
                        }
                    )

            if not include_stats:
                return {"success": True, "nets": nets}

            tracks, vias = [], []
            for item in self.board.GetTracks():
                if item.Type() == pcbnew.PCB_VIA_T:
                    vias.append(item.GetNetname())
                else:  # straight tracks and arcs; GetLength() is the arc length for arcs
                    tracks.append((item.GetNetname(), item.GetLength() / 1_000_000))
            stats = net_stats(tracks, vias, unit)
            empty = {"trackCount": 0, "trackLength": 0.0, "viaCount": 0}
            for net in nets:
                net["stats"] = dict(stats.get(net["name"], empty))
            return {"success": True, "nets": nets, "unit": unit}

        except Exception as e:
            logger.error(f"Error getting nets list: {str(e)}")
            return {
                "success": False,
                "message": "Failed to get nets list",
                "errorDetails": str(e),
            }

    def set_net_color(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Set or clear a net's display color override.

        This is pure ``.kicad_pro`` persistence (``net_settings.net_colors``)
        — there is no in-memory SWIG counterpart to update, since
        ``NETINFO_ITEM`` has no color getter/setter (see module docstring
        above ``apply_net_color_to_project_settings``).
        """
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            net_name = params.get("net")
            color = params.get("color")
            clear = params.get("clear", False)

            if not net_name:
                return {
                    "success": False,
                    "message": "Missing net name",
                    "errorDetails": "net parameter is required",
                }
            if not clear and not color:
                return {
                    "success": False,
                    "message": "Missing color",
                    "errorDetails": "color is required unless clear is true",
                }

            netinfo = self.board.GetNetInfo()
            nets_map = netinfo.NetsByName()
            if not nets_map.has_key(net_name):
                return {
                    "success": False,
                    "message": f"Net not found: {net_name}",
                    "errorDetails": f"'{net_name}' does not exist on the board",
                }

            kicad_rgb = None
            if not clear:
                try:
                    kicad_rgb = _hex_to_kicad_rgb(color)
                except ValueError as exc:
                    return {
                        "success": False,
                        "message": "Invalid color",
                        "errorDetails": str(exc),
                    }

            pro_path = None
            try:
                board_path = self.board.GetFileName()
                if board_path and board_path.endswith(".kicad_pcb"):
                    pro_path = str(Path(board_path).with_suffix(".kicad_pro"))
            except Exception:
                pro_path = None

            persist = persist_net_color_to_project(pro_path, net_name, kicad_rgb)
            if not persist.get("persisted"):
                return {
                    "success": False,
                    "message": "Failed to set net color",
                    "errorDetails": persist.get("warning", "unknown persistence error"),
                }

            result = {
                "success": True,
                "message": (
                    f"Cleared color for net: {net_name}"
                    if clear
                    else f"Set color for net {net_name} to {kicad_rgb}"
                ),
                "net": net_name,
                "color": kicad_rgb,
                "persisted": True,
                "projectFile": persist.get("projectFile"),
            }
            return result

        except Exception as e:
            logger.error(f"Error setting net color: {str(e)}")
            return {
                "success": False,
                "message": "Failed to set net color",
                "errorDetails": str(e),
            }

    def query_traces(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Query traces by net, layer, or bounding box"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            # Get filter parameters
            net_name = params.get("net")
            layer = params.get("layer")
            bbox = params.get("boundingBox")  # {x1, y1, x2, y2, unit}
            include_vias = params.get("includeVias", False)

            scale = 1000000  # nm to mm conversion factor
            traces = []
            vias = []

            # Process tracks
            for track in list(self.board.Tracks()):
                try:
                    # Check if it's a via
                    is_via = track.Type() == pcbnew.PCB_VIA_T

                    if is_via and not include_vias:
                        continue

                    # Filter by net
                    if net_name and track.GetNetname() != net_name:
                        continue

                    # Filter by layer (only for tracks, not vias)
                    if layer and not is_via:
                        layer_id = self.board.GetLayerID(layer)
                        if track.GetLayer() != layer_id:
                            continue

                    # Filter by bounding box
                    if bbox:
                        bbox_unit = bbox.get("unit", "mm")
                        bbox_scale = (
                            scale
                            if bbox_unit == "mm"
                            else (25400 if bbox_unit == "mil" else 25400000)
                        )
                        x1 = int(bbox.get("x1", 0) * bbox_scale)
                        y1 = int(bbox.get("y1", 0) * bbox_scale)
                        x2 = int(bbox.get("x2", 0) * bbox_scale)
                        y2 = int(bbox.get("y2", 0) * bbox_scale)

                        if is_via:
                            pos = track.GetPosition()
                            if not (x1 <= pos.x <= x2 and y1 <= pos.y <= y2):
                                continue
                        else:
                            start = track.GetStart()
                            end = track.GetEnd()
                            # Check if either endpoint is within bbox
                            start_in = x1 <= start.x <= x2 and y1 <= start.y <= y2
                            end_in = x1 <= end.x <= x2 and y1 <= end.y <= y2
                            if not (start_in or end_in):
                                continue

                    if is_via:
                        pos = track.GetPosition()
                        vias.append(
                            {
                                "uuid": track.m_Uuid.AsString(),
                                "position": {
                                    "x": pos.x / scale,
                                    "y": pos.y / scale,
                                    "unit": "mm",
                                },
                                "net": track.GetNetname(),
                                "netCode": track.GetNetCode(),
                                "diameter": _via_front_width(track) / scale,
                                "drill": track.GetDrillValue() / scale,
                            }
                        )
                    else:
                        start = track.GetStart()
                        end = track.GetEnd()
                        traces.append(
                            {
                                "uuid": track.m_Uuid.AsString(),
                                "net": track.GetNetname(),
                                "netCode": track.GetNetCode(),
                                "layer": self.board.GetLayerName(track.GetLayer()),
                                "width": track.GetWidth() / scale,
                                "start": {
                                    "x": start.x / scale,
                                    "y": start.y / scale,
                                    "unit": "mm",
                                },
                                "end": {
                                    "x": end.x / scale,
                                    "y": end.y / scale,
                                    "unit": "mm",
                                },
                                "length": track.GetLength() / scale,
                            }
                        )
                except Exception as track_err:
                    logger.warning(f"Skipping invalid track object: {track_err}")
                    continue

            result = {"success": True, "traceCount": len(traces), "traces": traces}

            if include_vias:
                result["viaCount"] = len(vias)
                result["vias"] = vias

            return result

        except Exception as e:
            logger.error(f"Error querying traces: {str(e)}")
            return {
                "success": False,
                "message": "Failed to query traces",
                "errorDetails": str(e),
            }

    def query_zones(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Query copper zones (filled pours) by net, layer, or bounding box.

        Returns one entry per zone with its net, layers, priority, fill state,
        and bounding box. Useful for auditing power planes / GND pours that
        ``query_traces`` does not report (zones are PCB_ZONE_T, not tracks).
        """
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            net_name = params.get("net")
            layer = params.get("layer")
            bbox = params.get("boundingBox")

            scale = 1000000  # nm -> mm
            target_layer_id = None
            if layer:
                target_layer_id = self.board.GetLayerID(layer)

            bbox_box = None
            if bbox:
                bbox_unit = bbox.get("unit", "mm")
                bbox_scale = (
                    scale if bbox_unit == "mm" else (25400 if bbox_unit == "mil" else 25400000)
                )
                bbox_box = (
                    int(bbox.get("x1", 0) * bbox_scale),
                    int(bbox.get("y1", 0) * bbox_scale),
                    int(bbox.get("x2", 0) * bbox_scale),
                    int(bbox.get("y2", 0) * bbox_scale),
                )

            zones_out = []
            for zone in list(self.board.Zones()):
                try:
                    z_net = zone.GetNetname()
                    if net_name and z_net != net_name:
                        continue

                    # A zone can span multiple copper layers; collect them.
                    layer_names = []
                    try:
                        layer_set = zone.GetLayerSet()
                        seq = (
                            layer_set.CuStack()
                            if hasattr(layer_set, "CuStack")
                            else layer_set.Seq()
                        )
                        for lid in seq:
                            layer_names.append(self.board.GetLayerName(lid))
                    except Exception:
                        layer_names = [self.board.GetLayerName(zone.GetLayer())]

                    if target_layer_id is not None:
                        if target_layer_id not in [self.board.GetLayerID(n) for n in layer_names]:
                            continue

                    bb = zone.GetBoundingBox()
                    bb_x1, bb_y1 = bb.GetLeft(), bb.GetTop()
                    bb_x2, bb_y2 = bb.GetRight(), bb.GetBottom()

                    if bbox_box is not None:
                        x1, y1, x2, y2 = bbox_box
                        # Reject if no overlap with filter bbox.
                        if bb_x2 < x1 or bb_x1 > x2 or bb_y2 < y1 or bb_y1 > y2:
                            continue

                    entry = {
                        "uuid": zone.m_Uuid.AsString(),
                        "net": z_net,
                        "netCode": zone.GetNetCode(),
                        "layers": layer_names,
                        "priority": (
                            zone.GetAssignedPriority()
                            if hasattr(zone, "GetAssignedPriority")
                            else 0
                        ),
                        "isFilled": bool(zone.IsFilled()),
                        "minThickness": zone.GetMinThickness() / scale,
                        "boundingBox": {
                            "x1": bb_x1 / scale,
                            "y1": bb_y1 / scale,
                            "x2": bb_x2 / scale,
                            "y2": bb_y2 / scale,
                            "unit": "mm",
                        },
                    }
                    # Area is only available when zone is filled.
                    try:
                        entry["filledArea"] = zone.GetFilledArea() / (scale * scale)
                    except Exception:
                        pass

                    zones_out.append(entry)
                except Exception as zone_err:
                    logger.warning(f"Skipping invalid zone object: {zone_err}")
                    continue

            return {
                "success": True,
                "zoneCount": len(zones_out),
                "zones": zones_out,
            }

        except Exception as e:
            logger.error(f"Error querying zones: {str(e)}")
            return {
                "success": False,
                "message": "Failed to query zones",
                "errorDetails": str(e),
            }

    def modify_trace(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Modify properties of an existing trace

        Allows changing trace width, layer, and net assignment.
        Find trace by UUID or position.
        """
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            # Identification parameters
            # The zod schema (src/tools/routing.ts) declares `traceUuid`, matching
            # delete_trace; `uuid` is kept for callers of the JSON-RPC path that
            # predate the schema alignment (#403).
            trace_uuid = params.get("traceUuid") or params.get("uuid")
            position = params.get("position")  # {x, y, unit}

            # Modification parameters
            new_width = params.get("width")  # in mm
            new_layer = params.get("layer")
            new_net = params.get("net")

            if not trace_uuid and not position:
                return {
                    "success": False,
                    "message": "Missing trace identifier",
                    "errorDetails": "Provide either 'traceUuid' or 'position' to identify the trace",
                }

            scale = 1000000  # nm to mm conversion

            # Find the track
            track = None

            if trace_uuid:
                for item in list(self.board.Tracks()):
                    if item.m_Uuid.AsString() == trace_uuid:
                        track = item
                        break
            elif position:
                pos_unit = position.get("unit", "mm")
                pos_scale = (
                    scale if pos_unit == "mm" else (25400 if pos_unit == "mil" else 25400000)
                )
                x_nm = int(position["x"] * pos_scale)
                y_nm = int(position["y"] * pos_scale)
                point = pcbnew.VECTOR2I(x_nm, y_nm)

                # Find closest track
                min_distance = float("inf")
                for item in list(self.board.Tracks()):
                    dist = self._point_to_track_distance(point, item)
                    if dist < min_distance:
                        min_distance = dist
                        track = item

                # Only accept if within 1mm
                if min_distance >= 1000000:
                    track = None

            if not track:
                return {
                    "success": False,
                    "message": "Track not found",
                    "errorDetails": "Could not find track with specified identifier",
                }

            # Check if it's a via (some modifications don't apply)
            is_via = track.Type() == pcbnew.PCB_VIA_T
            modifications = []

            # Apply modifications
            if new_width is not None:
                width_nm = int(new_width * scale)
                track.SetWidth(width_nm)
                modifications.append(f"width={new_width}mm")

            if new_layer and not is_via:
                layer_id = self.board.GetLayerID(new_layer)
                if layer_id < 0:
                    return {
                        "success": False,
                        "message": "Invalid layer",
                        "errorDetails": f"Layer '{new_layer}' not found",
                    }
                track.SetLayer(layer_id)
                modifications.append(f"layer={new_layer}")

            if new_net:
                netinfo = self.board.GetNetInfo()
                net = netinfo.GetNetItem(new_net)
                if not net:
                    return {
                        "success": False,
                        "message": "Invalid net",
                        "errorDetails": f"Net '{new_net}' not found",
                    }
                track.SetNet(net)
                modifications.append(f"net={new_net}")

            if not modifications:
                return {
                    "success": False,
                    "message": "No modifications specified",
                    "errorDetails": "Provide at least one of: width, layer, net",
                }

            return {
                "success": True,
                "message": f"Modified trace: {', '.join(modifications)}",
                "uuid": track.m_Uuid.AsString(),
                "modifications": modifications,
            }

        except Exception as e:
            logger.error(f"Error modifying trace: {str(e)}")
            return {
                "success": False,
                "message": "Failed to modify trace",
                "errorDetails": str(e),
            }

    def copy_routing_pattern(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Copy routing pattern from source components to target components

        This enables routing replication between identical component groups.
        The pattern is copied with a translation offset calculated from
        the position difference between source and target components.
        """
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            source_refs = params.get("sourceRefs", [])  # e.g., ["U1", "U2", "U3"]
            target_refs = params.get("targetRefs", [])  # e.g., ["U4", "U5", "U6"]
            include_vias = params.get("includeVias", True)
            trace_width = params.get("traceWidth")  # Optional override

            if not source_refs or not target_refs:
                return {
                    "success": False,
                    "message": "Missing component references",
                    "errorDetails": "Provide both 'sourceRefs' and 'targetRefs' arrays",
                }

            if len(source_refs) != len(target_refs):
                return {
                    "success": False,
                    "message": "Mismatched component counts",
                    "errorDetails": f"sourceRefs has {len(source_refs)} items, targetRefs has {len(target_refs)}",
                }

            scale = 1000000  # nm to mm conversion

            # Get footprints
            footprints = {fp.GetReference(): fp for fp in self.board.GetFootprints()}

            # Validate all references exist
            for ref in source_refs + target_refs:
                if ref not in footprints:
                    return {
                        "success": False,
                        "message": "Component not found",
                        "errorDetails": f"Component '{ref}' not found on board",
                    }

            # Calculate offset from first source to first target component
            source_fp = footprints[source_refs[0]]
            target_fp = footprints[target_refs[0]]
            source_pos = source_fp.GetPosition()
            target_pos = target_fp.GetPosition()

            offset_x = target_pos.x - source_pos.x
            offset_y = target_pos.y - source_pos.y

            # Build mapping from source refs to target refs
            ref_mapping = dict(zip(source_refs, target_refs))

            # Collect all nets connected to source components
            source_nets = set()
            source_pad_positions = []  # (x, y) in nm for geometric fallback
            for ref in source_refs:
                fp = footprints[ref]
                for pad in fp.Pads():
                    net_name = pad.GetNetname()
                    if net_name and net_name != "":
                        source_nets.add(net_name)
                    pos = pad.GetPosition()
                    source_pad_positions.append((pos.x, pos.y))

            if source_nets and params.get("allowSharedNets") is not True:
                shared = {
                    pad.GetNetname()
                    for fp in self.board.GetFootprints()
                    if fp.GetReference() not in source_refs
                    for pad in fp.Pads()
                    if pad.GetNetname() in source_nets
                }
                if shared:
                    raise ValueError(
                        "Nets extend outside sourceRefs: "
                        + ", ".join(sorted(shared))
                        + ". Include the whole group or set allowSharedNets=true to copy entire nets."
                    )

            # Build bounding box around source pads (with 5mm tolerance in nm)
            TOLERANCE_NM = int(5 * scale)
            if source_pad_positions:
                xs = [p[0] for p in source_pad_positions]
                ys = [p[1] for p in source_pad_positions]
                bbox_x1 = min(xs) - TOLERANCE_NM
                bbox_x2 = max(xs) + TOLERANCE_NM
                bbox_y1 = min(ys) - TOLERANCE_NM
                bbox_y2 = max(ys) + TOLERANCE_NM
            else:
                # Fall back to component position ± 25mm
                sp = source_fp.GetPosition()
                bbox_x1 = sp.x - int(25 * scale)
                bbox_x2 = sp.x + int(25 * scale)
                bbox_y1 = sp.y - int(25 * scale)
                bbox_y2 = sp.y + int(25 * scale)

            def point_in_bbox(px: int, py: int) -> bool:
                return bbox_x1 <= px <= bbox_x2 and bbox_y1 <= py <= bbox_y2

            # Collect traces: by net name (if available) OR by geometric proximity
            use_net_filter = len(source_nets) > 0
            traces_to_copy = []
            vias_to_copy = []

            for track in list(self.board.Tracks()):
                is_via = track.Type() == pcbnew.PCB_VIA_T

                if use_net_filter:
                    # Primary: net-based filter
                    if track.GetNetname() not in source_nets:
                        continue
                else:
                    # Fallback: geometric filter — trace start OR end inside source bbox
                    if is_via:
                        pos = track.GetPosition()
                        if not point_in_bbox(pos.x, pos.y):
                            continue
                    else:
                        s = track.GetStart()
                        e = track.GetEnd()
                        if not (point_in_bbox(s.x, s.y) or point_in_bbox(e.x, e.y)):
                            continue

                if is_via:
                    if include_vias:
                        vias_to_copy.append(track)
                else:
                    traces_to_copy.append(track)

            if not use_net_filter and params.get("allowSharedNets") is not True:
                if any(item.GetNetname() for item in traces_to_copy + vias_to_copy):
                    raise ValueError(
                        "Geometric selection contains copper with unrelated nets; "
                        "set allowSharedNets=true to explicitly opt in"
                    )
            filter_method = "net-based" if use_net_filter else "geometric (pads have no nets)"
            logger.info(
                f"copy_routing_pattern: {len(traces_to_copy)} traces, "
                f"{len(vias_to_copy)} vias selected via {filter_method}"
            )

            # Create new traces with offset
            created_traces = 0
            created_vias = 0

            for track in traces_to_copy:
                start = track.GetStart()
                end = track.GetEnd()

                # Create new track
                new_track = pcbnew.PCB_TRACK(self.board)
                new_track.SetStart(pcbnew.VECTOR2I(start.x + offset_x, start.y + offset_y))
                new_track.SetEnd(pcbnew.VECTOR2I(end.x + offset_x, end.y + offset_y))
                new_track.SetLayer(track.GetLayer())

                # Set width (use override or original)
                if trace_width:
                    new_track.SetWidth(int(trace_width * scale))
                else:
                    new_track.SetWidth(track.GetWidth())

                # Try to find corresponding target net
                # This is a simplification - more sophisticated mapping would be needed
                # for complex designs
                self.board.Add(new_track)
                created_traces += 1

            for via in vias_to_copy:
                pos = via.GetPosition()

                # Create new via
                new_via = pcbnew.PCB_VIA(self.board)
                new_via.SetPosition(pcbnew.VECTOR2I(pos.x + offset_x, pos.y + offset_y))
                new_via.SetWidth(_via_front_width(via))
                new_via.SetDrill(via.GetDrillValue())
                new_via.SetViaType(via.GetViaType())

                self.board.Add(new_via)
                created_vias += 1

            result = {
                "success": True,
                "message": f"Copied routing pattern: {created_traces} traces, {created_vias} vias",
                "filterMethod": filter_method,
                "offset": {"x": offset_x / scale, "y": offset_y / scale, "unit": "mm"},
                "createdTraces": created_traces,
                "createdVias": created_vias,
                "sourceComponents": source_refs,
                "targetComponents": target_refs,
            }

            return result

        except Exception as e:
            logger.error(f"Error copying routing pattern: {str(e)}")
            return {
                "success": False,
                "message": "Failed to copy routing pattern",
                "errorDetails": str(e),
            }

    def create_netclass(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new net class with specified properties"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            name = params.get("name")
            clearance = params.get("clearance")
            # Schema exposes "traceWidth"; older callers may send "trackWidth". Accept both.
            track_width = params.get("traceWidth", params.get("trackWidth"))
            via_diameter = params.get("viaDiameter")
            via_drill = params.get("viaDrill")
            uvia_diameter = params.get("uviaDiameter")
            uvia_drill = params.get("uviaDrill")
            diff_pair_width = params.get("diffPairWidth")
            diff_pair_gap = params.get("diffPairGap")
            nets = params.get("nets", [])

            if not name:
                return {
                    "success": False,
                    "message": "Missing netclass name",
                    "errorDetails": "name parameter is required",
                }

            # Net class DEFINITIONS live in <project>.kicad_pro (net_settings) on
            # KiCad 7+, not in the .kicad_pcb the SWIG board save writes. Resolve
            # the project file up front so the durable write below runs even if a
            # SWIG API (which shifted across KiCad 6->10) throws (issue #185).
            pro_path = None
            try:
                board_path = self.board.GetFileName()
                if board_path and board_path.endswith(".kicad_pcb"):
                    pro_path = str(Path(board_path).with_suffix(".kicad_pro"))
            except Exception:
                pro_path = None

            scale = 1000000  # mm to nm
            net_class_values: Dict[str, Any] = {}
            in_memory_warning = None
            registration_warning = None
            live_netclass = None

            # Best-effort in-memory NETCLASS for the live session. A SWIG failure
            # here is logged but must NOT skip the .kicad_pro persistence below,
            # which is the deterministic, SWIG-independent part (issue #185).
            try:
                # KiCad 6/7 returns NETCLASSES with .Find/.Add; KiCad 9/10 returns
                # a netclasses_map (SWIG-wrapped std::map) that is dict-like.
                net_classes = self.board.GetNetClasses()

                existing = None
                if hasattr(net_classes, "Find"):
                    existing = net_classes.Find(name)
                else:
                    try:
                        if name in net_classes:
                            existing = net_classes[name]
                    except Exception:
                        existing = None

                if existing is None:
                    netclass = pcbnew.NETCLASS(name)
                    if hasattr(net_classes, "Add"):
                        net_classes.Add(netclass)
                    else:
                        net_classes[name] = netclass
                else:
                    netclass = existing

                # Defensive setters — KiCad 10's NETCLASS dropped some legacy mutators.
                def _safe_set(method_name, value):
                    if value is None:
                        return
                    method = getattr(netclass, method_name, None)
                    if method is None:
                        return
                    try:
                        method(int(value * scale))
                    except Exception:
                        pass

                _safe_set("SetClearance", clearance)
                _safe_set("SetTrackWidth", track_width)
                _safe_set("SetViaDiameter", via_diameter)
                _safe_set("SetViaDrill", via_drill)
                _safe_set("SetMicroViaDiameter", uvia_diameter)
                _safe_set("SetMicroViaDrill", uvia_drill)
                _safe_set("SetDiffPairWidth", diff_pair_width)
                _safe_set("SetDiffPairGap", diff_pair_gap)

                live_netclass = netclass
                registration_warning = register_netclass_in_project_settings(
                    self.board, name, netclass
                )

                # Defensive accessors — KiCad 10's NETCLASS dropped some legacy getters.
                def _safe_get(method_name):
                    method = getattr(netclass, method_name, None)
                    if method is None:
                        return None
                    try:
                        return method() / scale
                    except Exception:
                        return None

                net_class_values = {
                    "clearance": _safe_get("GetClearance"),
                    "trackWidth": _safe_get("GetTrackWidth"),
                    "viaDiameter": _safe_get("GetViaDiameter"),
                    "viaDrill": _safe_get("GetViaDrill"),
                    "uviaDiameter": _safe_get("GetMicroViaDiameter"),
                    "uviaDrill": _safe_get("GetMicroViaDrill"),
                    "diffPairWidth": _safe_get("GetDiffPairWidth"),
                    "diffPairGap": _safe_get("GetDiffPairGap"),
                }
            except Exception as exc:
                in_memory_warning = "in-memory NETCLASS update failed: %s" % exc
                logger.warning("create_netclass: %s", in_memory_warning)

            # Persist the class DEFINITION (net_settings.classes) using the same
            # normalized values as the live path, so the persisted class can never
            # diverge from the request. Membership is persisted further down.
            project_props = {
                "clearance": clearance,
                "track_width": track_width,
                "via_diameter": via_diameter,
                "via_drill": via_drill,
                "microvia_diameter": uvia_diameter,
                "microvia_drill": uvia_drill,
                "diff_pair_width": diff_pair_width,
                "diff_pair_gap": diff_pair_gap,
            }
            persist = persist_netclass_to_project(pro_path, name, project_props)

            warnings = [
                w for w in (in_memory_warning, registration_warning, persist.get("warning")) if w
            ]
            if in_memory_warning and not persist.get("persisted"):
                # Neither the live board nor the project file received the class.
                return {
                    "success": False,
                    "message": "Failed to create net class",
                    "errorDetails": "; ".join(warnings),
                }

            # Membership: KiCad 7+ reads it from the project file
            # (net_settings.netclass_assignments), as assign_net_to_class writes it,
            # and from the in-memory settings that KiCad 9 writes back on save.
            # Report the nets that were actually written, not the ones requested.
            nets_map = self.board.GetNetInfo().NetsByName()
            resolved_names = {n: resolve_board_net_name(nets_map, n) for n in nets}
            # "GND" and "/GND" can resolve to the same board net: list it once.
            found = list(dict.fromkeys(r for r in resolved_names.values() if r))
            missing = [n for n, r in resolved_names.items() if not r]
            assigned: List[str] = []
            if found:
                for net_name in found:
                    if live_netclass is None:
                        break
                    try:
                        set_net_class_in_memory(nets_map[net_name], live_netclass)
                    except Exception as exc:
                        warnings.append(f"in-memory assignment of {net_name} failed: {exc}")
                membership = persist_net_assignments_to_project(pro_path, found, name)
                warning = register_memberships_in_project_settings(
                    self.board, found, name, pro_path
                )
                if warning:
                    warnings.append(warning)
                if membership.get("persisted"):
                    assigned = found
                elif membership.get("warning"):
                    warnings.append(membership["warning"])
            if missing:
                warnings.append("nets not on the board, not assigned: " + ", ".join(missing))

            result = {
                "success": True,
                "message": f"Created net class: {name}"
                + (f" with {len(assigned)} of {len(nets)} nets" if nets else ""),
                "netClass": {"name": name, "nets": assigned, **net_class_values},
                "persisted": persist.get("persisted", False),
            }
            if nets:
                result["netsAssigned"] = assigned
                result["netsNotAssigned"] = [
                    n for n in nets if resolved_names.get(n) not in assigned
                ]
            if persist.get("projectFile"):
                result["projectFile"] = persist["projectFile"]
            if warnings:
                result["warning"] = "; ".join(warnings)
            return result

        except Exception as e:
            logger.error(f"Error creating net class: {str(e)}")
            return {
                "success": False,
                "message": "Failed to create net class",
                "errorDetails": str(e),
            }

    def add_copper_pour(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a copper pour (zone) to the PCB"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            layer = params.get("layer", "F.Cu")
            net = params.get("net")
            clearance = params.get("clearance")
            min_width = params.get("minWidth", 0.2)
            points = params.get("outline", params.get("points", []))
            priority = params.get("priority", 0)
            fill_type = params.get("fillType", "solid")  # solid or hatched
            pad_connection = params.get("padConnection")  # thermal | solid | none
            pad_connection_modes = {
                "thermal": "ZONE_CONNECTION_THERMAL",
                "solid": "ZONE_CONNECTION_FULL",
                "none": "ZONE_CONNECTION_NONE",
            }
            if pad_connection is not None and pad_connection not in pad_connection_modes:
                return {
                    "success": False,
                    "message": "Invalid padConnection",
                    "errorDetails": "padConnection must be one of thermal, solid, none",
                }

            # If no outline provided, use board outline
            if not points or len(points) < 3:
                board_box = self.board.GetBoardEdgesBoundingBox()
                if board_box.GetWidth() > 0 and board_box.GetHeight() > 0:
                    scale = 1000000  # nm to mm
                    x1 = board_box.GetX() / scale
                    y1 = board_box.GetY() / scale
                    x2 = (board_box.GetX() + board_box.GetWidth()) / scale
                    y2 = (board_box.GetY() + board_box.GetHeight()) / scale

                    # Detect corner radius from Edge.Cuts arcs so the zone rectangle
                    # stays inside the rounded board corners (avoids zone visually
                    # extending outside Edge.Cuts before refill)
                    corner_radius = 0.0
                    edge_layer_id = self.board.GetLayerID("Edge.Cuts")
                    for item in self.board.GetDrawings():
                        if item.GetLayer() == edge_layer_id and item.GetClass() == "PCB_ARC":
                            r = item.GetRadius() / scale
                            if r > corner_radius:
                                corner_radius = r
                    # Inset the zone rectangle by the corner radius so its corners
                    # lie on the straight portions of the board edge.
                    inset = corner_radius
                    points = [
                        {"x": x1 + inset, "y": y1 + inset},
                        {"x": x2 - inset, "y": y1 + inset},
                        {"x": x2 - inset, "y": y2 - inset},
                        {"x": x1 + inset, "y": y2 - inset},
                    ]
                else:
                    return {
                        "success": False,
                        "message": "Missing outline",
                        "errorDetails": "Provide an outline array or add a board outline first",
                    }

            # Get layer ID
            layer_id = self.board.GetLayerID(layer)
            if layer_id < 0:
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' does not exist",
                }
            if not self.board.IsLayerEnabled(layer_id):
                # GetLayerID knows every layer KiCad supports, In30.Cu included;
                # only the enabled ones exist on this board.
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' is not enabled on this board",
                }

            # Create zone
            zone = pcbnew.ZONE(self.board)
            zone.SetLayer(layer_id)

            # Set net if provided. An unknown name used to be ignored, which
            # left a net-less zone on the board while reporting success.
            if net:
                netinfo = self.board.GetNetInfo()
                nets_map = netinfo.NetsByName()
                if not nets_map.has_key(net):
                    return {
                        "success": False,
                        "message": "Unknown net",
                        "errorDetails": f"Net '{net}' does not exist on the board",
                    }
                zone.SetNet(nets_map[net])

            # Set zone properties
            scale = 1000000  # mm to nm
            zone.SetAssignedPriority(priority)

            if clearance is not None:
                zone.SetLocalClearance(int(clearance * scale))

            zone.SetMinThickness(int(min_width * scale))

            if pad_connection is not None:
                zone.SetPadConnection(getattr(pcbnew, pad_connection_modes[pad_connection]))

            # Set fill type
            if fill_type == "hatched":
                zone.SetFillMode(pcbnew.ZONE_FILL_MODE_HATCH_PATTERN)
            else:
                zone.SetFillMode(pcbnew.ZONE_FILL_MODE_POLYGONS)

            # Create outline
            outline = zone.Outline()
            outline.NewOutline()  # Create a new outline contour first

            # Add points to outline
            for point in points:
                scale = (
                    1000000
                    if point.get("unit", "mm") == "mm"
                    else (25400 if point.get("unit", "mm") == "mil" else 25400000)
                )
                x_nm = int(point["x"] * scale)
                y_nm = int(point["y"] * scale)
                outline.Append(pcbnew.VECTOR2I(x_nm, y_nm))  # Add point to outline

            # Add zone to board
            self.board.Add(zone)

            # Fill zone
            # Note: Zone filling can cause issues with SWIG API
            # Comment out for now - zones will be filled when board is saved/opened in KiCAD
            # filler = pcbnew.ZONE_FILLER(self.board)
            # filler.Fill(self.board.Zones())

            return {
                "success": True,
                "message": "Added copper pour",
                "pour": {
                    "layer": layer,
                    "net": net,
                    "clearance": clearance,
                    "minWidth": min_width,
                    "priority": priority,
                    "fillType": fill_type,
                    "padConnection": pad_connection or "thermal",
                    "pointCount": len(points),
                },
            }

        except Exception as e:
            logger.error(f"Error adding copper pour: {str(e)}")
            return {
                "success": False,
                "message": "Failed to add copper pour",
                "errorDetails": str(e),
            }

    def route_differential_pair(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Route a differential pair between two sets of points or pads"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            start_pos = params.get("startPos")
            end_pos = params.get("endPos")
            # The schemas declare `positiveNet` / `negativeNet` (#407); `netPos` /
            # `netNeg` are the keys this handler historically read, kept so
            # existing callers keep working.
            net_pos = params.get("positiveNet") or params.get("netPos")
            net_neg = params.get("negativeNet") or params.get("netNeg")
            layer = params.get("layer", "F.Cu")
            width = params.get("width")
            gap = params.get("gap")

            if not start_pos or not end_pos or not net_pos or not net_neg:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "startPos, endPos, positiveNet, and negativeNet are required",
                }

            # Get layer ID
            layer_id = self.board.GetLayerID(layer)
            if layer_id < 0:
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' does not exist",
                }
            if not self.board.IsLayerEnabled(layer_id):
                # GetLayerID knows every layer KiCad supports, In30.Cu included;
                # only the enabled ones exist on this board.
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' is not enabled on this board",
                }

            # Get nets
            netinfo = self.board.GetNetInfo()
            nets_map = netinfo.NetsByName()

            net_pos_obj = nets_map[net_pos] if nets_map.has_key(net_pos) else None
            net_neg_obj = nets_map[net_neg] if nets_map.has_key(net_neg) else None

            if not net_pos_obj or not net_neg_obj:
                return {
                    "success": False,
                    "message": "Nets not found",
                    "errorDetails": "One or both nets specified for the differential pair do not exist",
                }

            # Get start and end points
            start_point = self._get_point(start_pos)
            end_point = self._get_point(end_pos)

            # Calculate offset vectors for the two traces
            # First, get the direction vector from start to end
            dx = end_point.x - start_point.x
            dy = end_point.y - start_point.y
            length = math.sqrt(dx * dx + dy * dy)

            if length <= 0:
                return {
                    "success": False,
                    "message": "Invalid points",
                    "errorDetails": "Start and end points must be different",
                }

            # Normalize direction vector
            dx /= length
            dy /= length

            # Get perpendicular vector
            px = -dy
            py = dx

            # Set default gap if not provided
            if gap is None:
                gap = 0.2  # mm

            # Convert to nm
            gap_nm = int(gap * 1000000)

            if width:
                trace_width_nm = int(width * 1000000)
            else:
                # Get default width from design rules or net class
                trace_width_nm = self.board.GetDesignSettings().GetCurrentTrackWidth()

            # `gap` is the edge-to-edge spacing, as KiCad's differential pair
            # rules define it, so the centrelines sit (gap + width) / 2 either
            # side of the path. Offsetting by gap / 2 left only gap - width of
            # copper between the traces, and overlapped them when width >= gap.
            offset_nm = (gap_nm + trace_width_nm) / 2
            offset_x = int(px * offset_nm)
            offset_y = int(py * offset_nm)

            # Create positive and negative trace points
            pos_start = pcbnew.VECTOR2I(
                int(start_point.x + offset_x), int(start_point.y + offset_y)
            )
            pos_end = pcbnew.VECTOR2I(int(end_point.x + offset_x), int(end_point.y + offset_y))
            neg_start = pcbnew.VECTOR2I(
                int(start_point.x - offset_x), int(start_point.y - offset_y)
            )
            neg_end = pcbnew.VECTOR2I(int(end_point.x - offset_x), int(end_point.y - offset_y))

            # Create positive trace
            pos_track = pcbnew.PCB_TRACK(self.board)
            pos_track.SetStart(pos_start)
            pos_track.SetEnd(pos_end)
            pos_track.SetLayer(layer_id)
            pos_track.SetNet(net_pos_obj)

            # Create negative trace
            neg_track = pcbnew.PCB_TRACK(self.board)
            neg_track.SetStart(neg_start)
            neg_track.SetEnd(neg_end)
            neg_track.SetLayer(layer_id)
            neg_track.SetNet(net_neg_obj)

            pos_track.SetWidth(trace_width_nm)
            neg_track.SetWidth(trace_width_nm)

            # Add tracks to board
            self.board.Add(pos_track)
            self.board.Add(neg_track)

            return {
                "success": True,
                "message": "Added differential pair traces",
                "diffPair": {
                    "posNet": net_pos,
                    "negNet": net_neg,
                    "layer": layer,
                    "width": pos_track.GetWidth() / 1000000,
                    "gap": gap,
                    "length": length / 1000000,
                },
            }

        except Exception as e:
            logger.error(f"Error routing differential pair: {str(e)}")
            return {
                "success": False,
                "message": "Failed to route differential pair",
                "errorDetails": str(e),
            }

    def _get_point(self, point_spec: Dict[str, Any]) -> pcbnew.VECTOR2I:
        """Convert point specification to KiCAD point"""
        if "x" in point_spec and "y" in point_spec:
            scale = (
                1000000
                if point_spec.get("unit", "mm") == "mm"
                else (25400 if point_spec.get("unit", "mm") == "mil" else 25400000)
            )
            x_nm = int(point_spec["x"] * scale)
            y_nm = int(point_spec["y"] * scale)
            return pcbnew.VECTOR2I(x_nm, y_nm)
        elif "pad" in point_spec and "componentRef" in point_spec:
            ref = point_spec["componentRef"]
            module = self.board.FindFootprintByReference(ref)
            if not module:
                raise ValueError(f"Component {ref} not found")
            # KiCad's FOOTPRINT has FindPadByNumber; there is no FindPadByName.
            pad = module.FindPadByNumber(str(point_spec["pad"]))
            if not pad:
                raise ValueError(f"Pad {point_spec['pad']} not found on {ref}")
            return pad.GetPosition()
        raise ValueError("Invalid point specification")

    def _point_to_track_distance(self, point: pcbnew.VECTOR2I, track: pcbnew.PCB_TRACK) -> float:
        """Calculate distance from point to track segment"""
        start = track.GetStart()
        end = track.GetEnd()

        # Vector from start to end
        v = pcbnew.VECTOR2I(end.x - start.x, end.y - start.y)
        # Vector from start to point
        w = pcbnew.VECTOR2I(point.x - start.x, point.y - start.y)

        # Length of track squared
        c1 = v.x * v.x + v.y * v.y
        if c1 == 0:
            return self._point_distance(point, start)

        # Projection coefficient
        c2 = float(w.x * v.x + w.y * v.y) / c1

        if c2 < 0:
            return self._point_distance(point, start)
        elif c2 > 1:
            return self._point_distance(point, end)

        # Point on line
        proj = pcbnew.VECTOR2I(int(start.x + c2 * v.x), int(start.y + c2 * v.y))
        return self._point_distance(point, proj)

    def _point_distance(self, p1: pcbnew.VECTOR2I, p2: pcbnew.VECTOR2I) -> float:
        """Calculate distance between two points"""
        dx = p1.x - p2.x
        dy = p1.y - p2.y
        return (dx * dx + dy * dy) ** 0.5

    # -----------------------------------------------------------------------
    # add_gnd_stitching_vias
    #
    # Originally prototyped in morningfire-pcb-automation:
    #   https://github.com/NiNjA-CodE/morningfire-pcb-automation
    #   (scripts/ground/add_gnd_vias.py — regex-on-PCB-text version)
    #
    # The version here uses the pcbnew API so it handles arbitrary
    # rotations, gets net IDs / clearances from the loaded board, and
    # works against the live in-memory board state (so two calls in
    # sequence — e.g. "around U1" then "across the board" — both see
    # the first call's placements). All copper layers are checked
    # because a through-hole via penetrates the full stackup; missing a
    # B.Cu collision check is the classic way GND-stitching tools
    # create silent shorts.
    # -----------------------------------------------------------------------
    def add_gnd_stitching_vias(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Drop GND stitching vias across the board, collision-checked on every copper layer.

        Strategies (combine freely):
          - ``grid``        Place candidates on a regular grid across the board
                            interior. Each candidate is accepted only if its
                            full keep-out radius is clear of every non-GND
                            segment / via / pad on every copper layer.
          - ``around_refs`` For each named footprint, try a small radius of
                            grid points around its anchor. Good for densifying
                            ground around noisy ICs (MCUs, switching
                            regulators, RF parts).
          - ``in_zones``    Restrict candidates to points actually inside the
                            filled polygons of GND copper zones, so each new
                            via lands on copper that's already a GND
                            equipotential. Highly recommended on boards where
                            the GND zone is fragmented — these vias
                            actually stitch the zones, not just float on
                            silkscreen.

        Args:
            gndNet: name of the ground net. Default: auto-detect from
                ``GND`` / ``GROUND`` / ``VSS`` in that order, else error.
            strategies: list of strategy names. Default ``["grid"]``.
                Pass ``["grid", "around_refs", "in_zones"]`` for the kitchen
                sink — collision check + intra-call dedupe means the
                strategies compose safely.
            viaSize: pad diameter mm. Default 0.6.
            viaDrill: drill diameter mm. Default 0.3.
            clearance: extra clearance beyond required mm. Default 0.2.
            spacing: grid spacing mm for ``grid`` and ``around_refs``.
                Default 5.0.
            densifyRefs: list of refs for ``around_refs``. Default [].
            densifyRadius: how many grid cells around each ref to try.
                Default 2 (5x5 candidate field per ref).
            edgeMargin: gap in mm between a via's copper and the board
                edge (bounding box and the real outline). Default 0.5.
            maxVias: maximum total placements (across all strategies).
                Default unlimited.
            dryRun: don't write, just return placements.

        Returns:
            ``{"success": True, "placed": [{"x", "y", "unit"}, ...],
                "summary": {...}}``
        """
        if not self.board:
            return {
                "success": False,
                "message": "No board is loaded",
                "errorDetails": "Load or create a board first",
            }

        try:
            return self._do_add_gnd_stitching(params)
        except Exception as e:
            import traceback

            logger.error(f"add_gnd_stitching_vias failed: {e}\n{traceback.format_exc()}")
            return {
                "success": False,
                "message": "add_gnd_stitching_vias failed",
                "errorDetails": str(e),
            }

    def _do_add_gnd_stitching(self, params: Dict[str, Any]) -> Dict[str, Any]:
        # --- Parse params ---
        gnd_net_name = params.get("gndNet")
        strategies = list(params.get("strategies") or ["grid"])
        for s in strategies:
            if s not in ("grid", "around_refs", "in_zones"):
                return {
                    "success": False,
                    "message": f"Unknown strategy '{s}'",
                    "errorDetails": "Valid strategies: grid, around_refs, in_zones",
                }

        via_size_mm = float(params.get("viaSize", 0.6))
        via_drill_mm = float(params.get("viaDrill", 0.3))
        if via_drill_mm >= via_size_mm:
            return {
                "success": False,
                "message": "Invalid via geometry",
                "errorDetails": "viaDrill must be smaller than viaSize",
            }
        too_small = via_below_board_minimums(self.board, via_size_mm, via_drill_mm)
        if too_small:
            return {
                "success": False,
                "message": "Via smaller than the board allows",
                "errorDetails": (
                    f"{'; '.join(too_small)}. Every via would break the rule, so none were "
                    "placed: pass viaSize and viaDrill at or above the board's minimums "
                    "(Board Setup > Constraints)"
                ),
            }
        clearance_mm = float(params.get("clearance", 0.2))
        spacing_mm = float(params.get("spacing", 5.0))
        densify_refs = list(params.get("densifyRefs") or [])
        densify_radius = int(params.get("densifyRadius", 2))
        edge_margin_mm = float(params.get("edgeMargin", 0.5))
        max_vias_raw = params.get("maxVias")
        max_vias = int(max_vias_raw) if max_vias_raw is not None else None
        dry_run = bool(params.get("dryRun", False))
        # Check the placed vias with KiCad's DRC (every rule: custom .kicad_dru rules such as
        # domain separations, which the geometric check above does not know) and take back
        # the ones it flags.
        verify_with_drc = bool(params.get("verifyWithDrc", False))

        scale = 1_000_000  # mm -> nm
        via_size_nm = int(via_size_mm * scale)
        via_drill_nm = int(via_drill_mm * scale)
        via_radius_nm = via_size_nm // 2
        clearance_nm = int(clearance_mm * scale)
        spacing_nm = int(spacing_mm * scale)
        edge_margin_nm = int(edge_margin_mm * scale)

        # --- Resolve GND net ---
        netinfo = self.board.GetNetInfo()
        nets_by_name = netinfo.NetsByName()
        gnd_net = None
        if gnd_net_name:
            if nets_by_name.has_key(gnd_net_name):
                gnd_net = nets_by_name[gnd_net_name]
            else:
                return {
                    "success": False,
                    "message": f"Net '{gnd_net_name}' not found",
                    "errorDetails": "Pass a net that exists on this board",
                }
        else:
            for candidate in ("GND", "GROUND", "VSS", "/GND"):
                if nets_by_name.has_key(candidate):
                    gnd_net = nets_by_name[candidate]
                    gnd_net_name = candidate
                    break
            if gnd_net is None:
                return {
                    "success": False,
                    "message": "No GND net detected",
                    "errorDetails": (
                        "Pass gndNet explicitly. Auto-detect tries " "GND / GROUND / VSS / /GND."
                    ),
                }
        gnd_net_code = gnd_net.GetNetCode()

        # --- Board outline bbox (for the grid + edge guard) ---
        edge_bb = self.board.GetBoardEdgesBoundingBox()
        if edge_bb.GetWidth() <= 0 or edge_bb.GetHeight() <= 0:
            return {
                "success": False,
                "message": "Board outline is missing or empty",
                "errorDetails": "Define Edge.Cuts before stitching vias",
            }
        # Real outline (rounded corners, notches) for the edge guard, as segments.
        edge_segments = _board_outline_segments(self.board)
        left, top = edge_bb.GetLeft(), edge_bb.GetTop()
        right, bottom = edge_bb.GetRight(), edge_bb.GetBottom()
        if edge_segments:
            # GetBoardEdgesBoundingBox() includes half the Edge.Cuts line width;
            # the outline polygon runs along the line centres. Take the limits from
            # the polygon so both guards measure from the same edge.
            xs = [c for x1, _, x2, _ in edge_segments for c in (x1, x2)]
            ys = [c for _, y1, _, y2 in edge_segments for c in (y1, y2)]
            left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
        # edgeMargin is the gap from the via's copper to the edge, so the via
        # centre sits edgeMargin + radius in. The outline guard below uses the
        # same distance: with a smaller inset here the whole first grid row and
        # column landed inside the band the outline guard refuses.
        edge_inset_nm = edge_margin_nm + via_radius_nm
        x_min = left + edge_inset_nm
        y_min = top + edge_inset_nm
        x_max = right - edge_inset_nm
        y_max = bottom - edge_inset_nm
        if x_max <= x_min or y_max <= y_min:
            return {
                "success": False,
                "message": "Edge margin too large for this board",
                "errorDetails": "Reduce edgeMargin or increase the outline",
            }

        # --- Gather obstacles (everything on a non-GND net we must dodge) ---
        # Tracks: list of (x1, y1, x2, y2, half_width)
        # Vias:   list of (cx, cy, radius)
        # Pads:   list of (cx, cy, half_extent) — circle through the pad corners
        obstacle_tracks: List[tuple] = []
        obstacle_vias: List[tuple] = []
        obstacle_pads: List[tuple] = []

        for track in self.board.GetTracks():
            if track.GetNetCode() == gnd_net_code:
                continue
            # The rest of this module uses the string-class check rather
            # than `isinstance(track, pcbnew.PCB_VIA)` — match that for
            # consistency and because isinstance against the SWIG type
            # works unreliably under test stubs.
            is_via = False
            try:
                is_via = track.GetClass() == "PCB_VIA"
            except Exception:
                is_via = False
            if is_via:
                pos = track.GetPosition()
                width = _via_front_width(track)
                drill = 0
                try:
                    drill = track.GetDrill()
                except Exception:
                    pass
                obstacle_vias.append((pos.x, pos.y, max(width, drill) // 2))
            else:
                half_width = track.GetWidth() // 2
                # A PCB_ARC recorded as the straight chord between its
                # endpoints UNDER-estimates the region it occupies: a via
                # sitting in the bulge between chord and arc passes the
                # clearance check and shorts the trace (#192). Approximate the
                # arc by a chain of short chords instead — over-approximating
                # an obstacle is safe, under-approximating is the bug.
                arc_points = _arc_polyline_points(track)
                if arc_points:
                    for (ax1, ay1), (ax2, ay2) in zip(arc_points, arc_points[1:]):
                        obstacle_tracks.append((ax1, ay1, ax2, ay2, half_width))
                else:
                    s, e = track.GetStart(), track.GetEnd()
                    obstacle_tracks.append((s.x, s.y, e.x, e.y, half_width))

        # Drilled holes of every net (same-net vias and through-hole pads included): a new via
        # keeps the board's hole-to-hole minimum from each, or it lands on an existing GND via
        # (two drills at one spot) or next to a mounting hole.
        holes: List[tuple] = []
        for track in self.board.GetTracks():
            try:
                if track.GetClass() == "PCB_VIA":
                    pos = track.GetPosition()
                    holes.append((pos.x, pos.y, track.GetDrill() // 2))
            except Exception:
                pass
        for fp in self.board.GetFootprints():
            for pad in fp.Pads():
                try:
                    drill = pad.GetDrillSize()
                    if drill.x > 0 or drill.y > 0:
                        pos = pad.GetPosition()
                        holes.append((pos.x, pos.y, max(drill.x, drill.y) // 2))
                except Exception:
                    pass
        try:
            hole_to_hole_nm = int(self.board.GetDesignSettings().m_HoleToHoleMin)
        except Exception:
            hole_to_hole_nm = int(0.25 * scale)

        for fp in self.board.GetFootprints():
            for pad in fp.Pads():
                pad_net = pad.GetNetCode()
                if pad_net == gnd_net_code:
                    continue
                p = pad.GetPosition()
                sz = pad.GetSize()
                # Half the diagonal: the circle that holds a rectangular pad at
                # any rotation. Half the longer side (the old value) leaves the
                # corners outside, and vias landed next to them.
                half_extent = int(math.ceil(math.hypot(sz.x, sz.y) / 2))
                obstacle_pads.append((p.x, p.y, half_extent))

        logger.info(
            f"add_gnd_stitching_vias: {len(obstacle_tracks)} tracks, "
            f"{len(obstacle_vias)} vias, {len(obstacle_pads)} pads to avoid"
        )

        # --- In-zone test (cached per call) ---
        gnd_zones = [z for z in self.board.Zones() if z.GetNetCode() == gnd_net_code]

        def in_any_gnd_zone(x_nm: int, y_nm: int) -> bool:
            pt = pcbnew.VECTOR2I(x_nm, y_nm)
            for z in gnd_zones:
                try:
                    if z.HitTestFilledArea(z.GetLayer(), pt, 0):
                        return True
                except Exception:
                    # API variant: take any zone in whose bbox we sit
                    bb = z.GetBoundingBox()
                    if (
                        bb.GetLeft() <= x_nm <= bb.GetRight()
                        and bb.GetTop() <= y_nm <= bb.GetBottom()
                    ):
                        return True
            return False

        # Rule areas that forbid vias (antenna or module keep-outs): a stitching via
        # inside one is a DRC error ("items not allowed"). BOARD.Zones() holds only
        # board-level zones; a module's keep-out (e.g. RF_Module:ESP-12E) lives in
        # its footprint's Zones(), in board coordinates.
        rule_area_candidates = list(self.board.Zones())
        for fp in self.board.GetFootprints():
            try:
                rule_area_candidates.extend(fp.Zones())
            except Exception:
                continue
        via_keepouts = []
        for z in rule_area_candidates:
            try:
                # pcbnew returns real booleans; anything else (a test double) is not a keep-out
                if z.GetIsRuleArea() is True and z.GetDoNotAllowVias() is True:
                    via_keepouts.append(z.Outline())
            except Exception:
                continue

        def in_via_keepout(x_nm: int, y_nm: int) -> bool:
            pt = pcbnew.VECTOR2I(x_nm, y_nm)
            for outline in via_keepouts:
                try:
                    if outline.Collide(pt, via_radius_nm) is True:
                        return True
                except Exception:
                    continue
            return False

        # --- Collision check closure (all-layer) ---
        placed_via_centres: List[tuple] = []  # nm coords of vias placed this call

        def can_place(x_nm: int, y_nm: int) -> bool:
            # Boundary
            if not (x_min <= x_nm <= x_max and y_min <= y_nm <= y_max):
                return False
            if via_keepouts and in_via_keepout(x_nm, y_nm):
                return False
            # The bbox test alone lets a via into a rounded corner: keep the via's
            # copper edgeMargin away from the real outline as well.
            if edge_segments and not _clear_of_segments(x_nm, y_nm, edge_segments, edge_inset_nm):
                return False

            # Distance against placed-this-call vias (avoid clumping)
            min_self = via_size_nm + clearance_nm
            for ox, oy in placed_via_centres:
                dx = x_nm - ox
                dy = y_nm - oy
                if dx * dx + dy * dy < min_self * min_self:
                    return False

            # Tracks
            for x1, y1, x2, y2, hw in obstacle_tracks:
                min_dist = via_radius_nm + hw + clearance_nm
                if _point_to_segment_distance_nm(x_nm, y_nm, x1, y1, x2, y2) < min_dist:
                    return False

            # Vias
            for vx, vy, vr in obstacle_vias:
                min_dist = via_radius_nm + vr + clearance_nm
                dx = x_nm - vx
                dy = y_nm - vy
                if dx * dx + dy * dy < min_dist * min_dist:
                    return False

            # Holes: drill-to-drill spacing against every existing hole
            for hx, hy, hr in holes:
                min_dist = via_drill_nm // 2 + hr + hole_to_hole_nm
                dx = x_nm - hx
                dy = y_nm - hy
                if dx * dx + dy * dy < min_dist * min_dist:
                    return False

            # Pads: circle through the pad corners (half the diagonal). Holds at any
            # pad rotation, but is generous for long thin pads (0.3 x 2 mm becomes
            # a circle ~2 mm across); an exact rotated-rectangle distance would be
            # tighter.
            for px, py, ph in obstacle_pads:
                min_dist = via_radius_nm + ph + clearance_nm
                dx = x_nm - px
                dy = y_nm - py
                if dx * dx + dy * dy < min_dist * min_dist:
                    return False

            return True

        # --- Build candidate list per strategy ---
        candidates: List[tuple] = []
        if "around_refs" in strategies:
            if not densify_refs:
                logger.warning("around_refs strategy requested but densifyRefs is empty")
            fps_by_ref = {fp.GetReference(): fp for fp in self.board.GetFootprints()}
            for ref in densify_refs:
                fp = fps_by_ref.get(ref)
                if not fp:
                    logger.warning(f"densifyRefs: {ref!r} not found")
                    continue
                cx = fp.GetPosition().x
                cy = fp.GetPosition().y
                for dx in range(-densify_radius, densify_radius + 1):
                    for dy in range(-densify_radius, densify_radius + 1):
                        candidates.append((cx + dx * spacing_nm, cy + dy * spacing_nm))

        if "grid" in strategies or "in_zones" in strategies:
            x = x_min
            while x <= x_max:
                y = y_min
                while y <= y_max:
                    candidates.append((x, y))
                    y += spacing_nm
                x += spacing_nm

        # --- Filter + place ---
        in_zones_only = "in_zones" in strategies
        skipped_by_zone = 0
        skipped_by_collision = 0
        placed_meta: List[Dict[str, Any]] = []

        for cx, cy in candidates:
            if max_vias is not None and len(placed_meta) >= max_vias:
                break
            if in_zones_only and not in_any_gnd_zone(cx, cy):
                skipped_by_zone += 1
                continue
            if not can_place(cx, cy):
                skipped_by_collision += 1
                continue
            placed_via_centres.append((cx, cy))
            placed_meta.append(
                {
                    "x": round(cx / scale, 3),
                    "y": round(cy / scale, 3),
                    "unit": "mm",
                }
            )

        # --- Write to board ---
        new_vias: List[Any] = []
        if not dry_run:
            f_cu = self.board.GetLayerID("F.Cu")
            b_cu = self.board.GetLayerID("B.Cu")
            for cx, cy in placed_via_centres:
                via = pcbnew.PCB_VIA(self.board)
                via.SetPosition(pcbnew.VECTOR2I(cx, cy))
                via.SetWidth(via_size_nm)
                via.SetDrill(via_drill_nm)
                via.SetLayerPair(f_cu, b_cu)
                via.SetNet(gnd_net)
                # A stitching via touches no track, only zones. KiCad's connectivity
                # gives such a via the net of the copper it sits in unless it is a
                # "free" via: placed into an existing fill of an inner power plane
                # (4-layer board), it became a +12V / +3V3 via on the next save.
                if hasattr(via, "SetIsFree"):
                    via.SetIsFree(True)
                self.board.Add(via)
                new_vias.append(via)

        drc_rejected: List[Dict[str, Any]] = []
        drc_note = None
        drc_runs = 0
        if not dry_run and new_vias and verify_with_drc:
            drc_rejected, drc_note, drc_runs = _drc_reject_vias(self.board, new_vias)
            if drc_rejected:
                gone = {(r["x"], r["y"]) for r in drc_rejected}
                placed_meta = [m for m in placed_meta if (m["x"], m["y"]) not in gone]

        return {
            "success": True,
            "placed": placed_meta,
            "summary": {
                "gnd_net": gnd_net_name,
                "placed_count": len(placed_meta),
                "candidates_evaluated": len(candidates),
                "skipped_by_zone_membership": skipped_by_zone,
                "skipped_by_collision": skipped_by_collision,
                "strategies": strategies,
                "dry_run": dry_run,
                "via_size_mm": via_size_mm,
                "via_drill_mm": via_drill_mm,
                "clearance_mm": clearance_mm,
                "spacing_mm": spacing_mm,
                "drc_rejected": drc_rejected,
                **({"drc_runs": drc_runs} if verify_with_drc and not dry_run else {}),
                **({"drc_note": drc_note} if drc_note else {}),
            },
        }


_DRC_VIA_TYPES = {
    "clearance",
    "hole_clearance",
    "hole_to_hole",
    "items_not_allowed",
    "shorting_items",
    "copper_edge_clearance",
    "drill_out_of_range",
    "via_diameter",
    "annular_width",
}


# Wall-clock budget for verifyWithDrc's kicad-cli runs, all of them together. The Node bridge
# gives add_gnd_stitching_vias LONG_COMMAND_TIMEOUT_MS (600 s, src/command-timeout.ts);
# the budget leaves room for the stitching itself and the reply.
_DRC_VERIFY_BUDGET_S = 480.0


def _write_board_copy(board: Any, path: str) -> None:
    """Write *board* to *path* without touching the live board or its project.

    pcbnew.SaveBoard() is not a plain write: it runs BuildConnectivity() and
    SynchronizeNetsAndNetClasses() on the board it is given and, unless
    aSkipSettings is set, saves the project under the new name, which points the
    in-memory project at the temporary directory. The PCB_IO writer only writes.
    """
    io_mgr = getattr(pcbnew, "PCB_IO_MGR", None) or getattr(pcbnew, "IO_MGR", None)  # 8+ / 7
    if io_mgr is None:
        raise RuntimeError("this pcbnew has no PCB_IO_MGR to write a board copy")
    io_mgr.Save(io_mgr.KICAD_SEXP, path, board)


# kicad-cli lists at most this many violations of one type (there is no option to
# raise it). A type at the limit may hide more vias, so DRC runs again.
_DRC_TYPE_LIMIT = 199


def via_below_board_minimums(board: Any, size_mm: float, drill_mm: float) -> List[str]:
    """The board-wide via minimums (Board Setup > Constraints) that a *size_mm* /
    *drill_mm* via breaks, as sentences; empty when it meets them or they can't be read.
    Custom .kicad_dru rules are not read here; verifyWithDrc catches those."""
    try:
        ds = board.GetDesignSettings()
    except Exception:
        return []
    out = []
    checks = (
        ("m_ViasMinSize", size_mm, "via diameter"),
        ("m_MinThroughDrill", drill_mm, "through-hole drill"),
        ("m_ViasMinAnnularWidth", (size_mm - drill_mm) / 2, "via annular ring"),
    )
    for attr, value, what in checks:
        try:
            minimum = int(getattr(ds, attr)) / 1e6
        except Exception:
            continue
        if minimum > 0 and value < minimum - 1e-9:
            out.append(f"{what} {value:g} mm is below the board's minimum {minimum:g} mm")
    return out


def _run_drc(cli: str, args: List[str], timeout_s: float) -> Any:
    # --all-track-errors: by default DRC reports only the first clearance error per
    # track, so of several vias too close to one track some went unreported and stayed.
    return subprocess.run(
        [cli, "pcb", "drc", *args],
        capture_output=True,
        timeout=timeout_s,
        check=False,
        stdin=subprocess.DEVNULL,  # the server's stdin is the JSON-RPC pipe
        creationflags=windows_no_console_flags(),
    )


def _cli_output_tail(proc: Any, limit: int = 400) -> str:
    text = ""
    for stream in (getattr(proc, "stderr", None), getattr(proc, "stdout", None)):
        if stream:
            text = (
                stream.decode("utf-8", "replace") if isinstance(stream, bytes) else stream
            ).strip()
            if text:
                break
    text = " ".join(text.split())
    return text if len(text) <= limit else "..." + text[-limit:]


def _drc_reject_vias(
    board: Any, vias: List[Any]
) -> Tuple[List[Dict[str, Any]], Optional[str], int]:
    """Run kicad-cli DRC on a copy of *board* (with its .kicad_pro / .kicad_dru) and remove
    from *board* every via of *vias* that a clearance-type violation names.

    kicad-cli reports at most ``_DRC_TYPE_LIMIT`` violations of a type, so while a via-type
    comes back at that limit and the run removed vias, DRC runs again on a copy without
    them. Returns (removed [{x, y, rule}], note when the check could not run or is
    partial, DRC runs)."""
    from utils.kicad_cli import resolve_kicad_cli

    cli = resolve_kicad_cli()
    src = board.GetFileName() if hasattr(board, "GetFileName") else ""
    if not cli or not src:
        return [], "verifyWithDrc skipped: kicad-cli or the board file was not found", 0
    by_uuid = {v.m_Uuid.AsString(): v for v in vias}
    deadline = time.monotonic() + _DRC_VERIFY_BUDGET_S
    # The copy's zone fills predate the new vias: refill (kicad-cli 10+, probed once per
    # executable as run_drc does), or else ignore violations against zones (a refill
    # knocks the fill back from the via). kicad-cli 8 already has --all-track-errors.
    from commands.design_rules import DesignRuleCommands

    refilled = DesignRuleCommands._cli_supports_refill(cli)
    args = ["--all-track-errors", *(["--refill-zones"] if refilled else [])]
    removed: List[Dict[str, Any]] = []
    notes: List[str] = []
    runs = 0
    with tempfile.TemporaryDirectory() as tmp:
        stem = os.path.splitext(os.path.basename(src))[0]
        copy = os.path.join(tmp, stem + ".kicad_pcb")
        # Net classes and custom rules come from the project files next to the board.
        for ext in (".kicad_pro", ".kicad_dru"):
            side = os.path.splitext(src)[0] + ext
            if os.path.exists(side):
                shutil.copy(side, os.path.join(tmp, stem + ext))
        report = os.path.join(tmp, "drc.json")
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 1:
                notes.append(
                    f"DRC ran out of its {_DRC_VERIFY_BUDGET_S:.0f} s after {runs} runs; the "
                    "vias still on the board were not all checked, run run_drc to check them"
                )
                break
            try:
                _write_board_copy(board, copy)
            except Exception as exc:
                notes.append(f"verifyWithDrc skipped: could not write a board copy ({exc})")
                break
            if os.path.exists(report):
                os.remove(report)
            try:
                proc = _run_drc(cli, [*args, "--format", "json", "-o", report, copy], remaining)
            except subprocess.TimeoutExpired:
                notes.append(
                    f"verifyWithDrc stopped: DRC took longer than {_DRC_VERIFY_BUDGET_S:.0f} s; "
                    "the vias still on the board were kept, run run_drc to check them"
                )
                break
            runs += 1
            if not os.path.exists(report):
                code = getattr(proc, "returncode", "?")
                notes.append(
                    f"verifyWithDrc stopped: kicad-cli wrote no DRC report (exit {code}): "
                    f"{_cli_output_tail(proc) or 'no output'}"
                )
                break
            try:
                with open(report, encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception as exc:
                notes.append(f"verifyWithDrc stopped: the DRC report could not be read ({exc})")
                break
            counts: Dict[str, int] = {}
            removed_now = 0
            for v in data.get("violations", []):
                kind = v.get("type")
                counts[kind] = counts.get(kind, 0) + 1
                if kind not in _DRC_VIA_TYPES:
                    continue
                if not refilled and any(
                    i.get("description", "").startswith("Zone") for i in v.get("items", [])
                ):
                    continue
                for item in v.get("items", []):
                    via = by_uuid.pop(item.get("uuid", ""), None)
                    if via is None:
                        continue
                    pos = via.GetPosition()
                    removed.append(
                        {"x": round(pos.x / 1e6, 3), "y": round(pos.y / 1e6, 3), "rule": kind}
                    )
                    delete_board_item(board, via)
                    removed_now += 1
            full = sorted(k for k in _DRC_VIA_TYPES if counts.get(k, 0) >= _DRC_TYPE_LIMIT)
            if not full or not by_uuid:
                break
            if not removed_now:
                notes.append(
                    f"DRC listed the most it reports ({_DRC_TYPE_LIMIT}) of {', '.join(full)}, "
                    "none of them on a new via; new vias past that limit were not checked, "
                    "run run_drc to check them"
                )
                break
    if not refilled:
        notes.append(
            "this kicad-cli cannot refill zones (that came in KiCad 10): violations against "
            "zone fills were not checked"
        )
    return removed, ("; ".join(notes) or None), runs


# ---------------------------------------------------------------------------
# Module-level geometry helper (used by add_gnd_stitching_vias collision check)
# ---------------------------------------------------------------------------


# Chord count for arc approximation. 8 chords keeps the worst-case sagitta
# (the gap between a chord and the arc it spans) under ~2% of the radius, which
# is far below any realistic via-to-track clearance, while staying cheap in the
# obstacle-gathering loop.
_ARC_CHORD_SEGMENTS = 8


def _via_front_width(via: Any) -> int:
    """Return a via's front-copper width in nanometres, across KiCad 8, 9 and 10.

    KiCad 9 moved vias onto per-layer padstacks, so ``PCB_VIA`` gained
    ``GetWidth( PCB_LAYER_ID )`` and the ``GetFrontWidth()`` convenience wrapper
    that forwards to it (``pcbnew/pcb_track.h`` 9.0 lines 433 and 437). The
    inherited no-argument ``GetWidth()`` survives only to satisfy the parent
    class and now trips a ``wxCHECK_MSG`` -- ``pcbnew/pcb_track.cpp`` 9.0:381
    and 10.0:387, "PCB_VIA::GetWidth called without a layer argument". Under a
    stable Windows build that surfaces as a modal wxWidgets debug alert, once
    per via, which is what users actually hit.

    The check returns ``m_padStack.Size( PADSTACK::ALL_LAYERS ).x``, so the
    returned value was never wrong. The defect is the dialog, not the geometry.

    KiCad 8 has neither accessor: its ``PCB_VIA`` only inherits
    ``PCB_TRACK::GetWidth()`` (``pcbnew/pcb_track.h`` 8.0 line 107), where the
    call is legal and silent. This server still supports 8.0 in CI, so calling
    ``GetFrontWidth()`` unconditionally would trade a cosmetic warning on 9/10
    for a hard ``AttributeError`` on 8 -- and passing ``F_Cu`` explicitly would
    raise ``TypeError`` there for the same reason.

    Probing for the attribute rather than branching on a version string keeps
    this correct for any build that backports or drops the accessor, and works
    with the test doubles, which define only the methods a case needs.
    """
    front_width = getattr(via, "GetFrontWidth", None)
    if front_width is not None:
        return int(front_width())
    # KiCad 8 and earlier: the inherited accessor is the only one, and is the
    # correct call there -- a via had a single width across all layers.
    return int(via.GetWidth())


def _arc_polyline_points(track: Any) -> List[Tuple[int, int]]:
    """Sample a PCB_ARC into points for a chord-chain approximation.

    Returns ``[]`` for anything that is not an arc, so the caller falls back to
    its straight-segment handling. Never raises: an obstacle we cannot sample
    must degrade to the chord rather than abort the whole stitching run.

    The module checks item class by ``GetClass()`` string rather than
    ``isinstance`` -- see the note in ``add_gnd_stitching_vias`` -- and the test
    doubles set ``GetClass`` directly, so this matches that convention.
    """
    try:
        if track.GetClass() != "PCB_ARC":
            return []
    except Exception:
        return []

    try:
        centre = track.GetCenter()
        cx, cy = int(centre.x), int(centre.y)
        start, end = track.GetStart(), track.GetEnd()
        sx, sy = int(start.x), int(start.y)
        ex, ey = int(end.x), int(end.y)
    except Exception:
        return []

    radius = math.hypot(sx - cx, sy - cy)
    if radius <= 0:
        return []

    start_angle = math.atan2(sy - cy, sx - cx)
    end_angle = math.atan2(ey - cy, ex - cx)
    sweep = end_angle - start_angle

    # Pick the sweep direction that passes through the arc's midpoint, so a
    # major arc is not approximated by the minor one on the other side.
    try:
        mid = track.GetMid()
        mid_angle = math.atan2(int(mid.y) - cy, int(mid.x) - cx)

        def _normalise(a: float) -> float:
            while a <= -math.pi:
                a += 2 * math.pi
            while a > math.pi:
                a -= 2 * math.pi
            return a

        # If the midpoint does not lie within the shorter sweep, go the long way.
        short = _normalise(sweep)
        to_mid = _normalise(mid_angle - start_angle)
        if short == 0 or (to_mid / short) < 0 or abs(to_mid) > abs(short):
            sweep = short - math.copysign(2 * math.pi, short)
        else:
            sweep = short
    except Exception:
        # No usable midpoint: fall back to the shorter sweep.
        while sweep <= -math.pi:
            sweep += 2 * math.pi
        while sweep > math.pi:
            sweep -= 2 * math.pi

    # Sample on a slightly LARGER radius so the chords circumscribe the arc
    # instead of cutting inside it. Chords through points on the true arc are
    # secants: their midpoints sag inward by r*(1 - cos(half_step)), which
    # under-states the obstacle — the same defect as #192, just smaller.
    # Dividing by cos(half_step) puts each chord's midpoint back on the true
    # radius, so the chain never reads as further from a point than the arc is.
    half_step = abs(sweep) / (2 * _ARC_CHORD_SEGMENTS)
    sample_radius = radius / math.cos(half_step) if half_step else radius

    points: List[Tuple[int, int]] = []
    for i in range(_ARC_CHORD_SEGMENTS + 1):
        angle = start_angle + sweep * (i / _ARC_CHORD_SEGMENTS)
        points.append(
            (
                int(cx + sample_radius * math.cos(angle)),
                int(cy + sample_radius * math.sin(angle)),
            )
        )
    return points


def _board_outline_segments(board: Any) -> List[Tuple[int, int, int, int]]:
    """Edge.Cuts outline as straight segments in nm (arcs polygonised), or [] if unavailable."""
    try:
        outline = pcbnew.SHAPE_POLY_SET()
        try:
            # KiCad 9 and 10: (aOutlines, bool aInferOutlineIfNecessary, aErrorHandler=None, ...).
            ok = board.GetBoardPolygonOutlines(outline, False)
        except TypeError:
            # KiCad 8: the second parameter is an OUTLINE_ERROR_HANDLER*, so SWIG
            # rejects False with TypeError; call it with the outline alone.
            ok = board.GetBoardPolygonOutlines(outline)
        if not ok:
            return []
        count = outline.OutlineCount()
        if not isinstance(count, int):  # pcbnew stub in tests
            return []
        segments = []
        for i in range(count):
            chains = [outline.Outline(i)] + [
                outline.Hole(i, h) for h in range(outline.HoleCount(i))
            ]
            for chain in chains:
                for k in range(chain.SegmentCount()):
                    seg = chain.CSegment(k)
                    segments.append((int(seg.A.x), int(seg.A.y), int(seg.B.x), int(seg.B.y)))
        return segments
    except Exception as exc:  # stubs / old builds: the bbox guard still applies
        logger.debug(f"board outline segments unavailable: {exc}")
        return []


def _clear_of_segments(
    x: int, y: int, segments: List[Tuple[int, int, int, int]], min_dist: float
) -> bool:
    """True when (x, y) is at least ``min_dist`` from every segment."""
    return all(
        _point_to_segment_distance_nm(x, y, x1, y1, x2, y2) >= min_dist
        for x1, y1, x2, y2 in segments
    )


def _point_to_segment_distance_nm(px: int, py: int, x1: int, y1: int, x2: int, y2: int) -> float:
    """Shortest distance (nm) from point (px,py) to segment (x1,y1)-(x2,y2).

    Pure integer-friendly variant of the standard projection formula;
    used in the hot loop of GND-stitching collision detection so we
    avoid building VECTOR2I objects per call.
    """
    dx = x2 - x1
    dy = y2 - y1
    if dx == 0 and dy == 0:
        ex: float = px - x1
        ey: float = py - y1
        return (ex * ex + ey * ey) ** 0.5
    denom = dx * dx + dy * dy
    t = ((px - x1) * dx + (py - y1) * dy) / denom
    if t < 0:
        t = 0
    elif t > 1:
        t = 1
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    ex = px - proj_x
    ey = py - proj_y
    return (ex * ex + ey * ey) ** 0.5
