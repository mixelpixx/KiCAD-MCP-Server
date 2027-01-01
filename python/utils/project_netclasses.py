"""Read ``.kicad_pro`` net-class definitions and apply them to a SWIG board.

KiCad 7+ stores net-class definitions in the project file
(``net_settings.classes``), not the board. ``pcbnew.LoadBoard()`` reads only
the ``.kicad_pcb``, so a board loaded headless carries just the stock
Default class. ``pcbnew.ExportSpecctraDSN()`` then exports every net under a
single ``kicad_default`` DSN class at Default width/clearance, silently
dropping the user's class rules — a power net gets handed to Freerouting at
signal width with no warning (#302).

These helpers rebuild the board's ``NET_SETTINGS`` from the project file so
KiCad's own exporter sees the same classes the GUI would and natively emits
per-class ``(class ...)`` blocks, via padstacks, and rules. Verified against
real KiCad 10: applying a 2.0 mm "Power" class over two nets makes
``ExportSpecctraDSN`` write ``(class Power PWR PWR2 (circuit (use_via
"Via[0-1]_1200:600_um")) (rule (width 2000) (clearance 350)))``, register
the via padstack in the library, and drop the claimed nets from
``kicad_default`` — byte-identical to a project-loaded GUI export.
"""

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("kicad_interface")


# How each regex character of a net name is written so KiCad's matcher reads it
# literally. Checked against KiCad 10.0.7's NET_SETTINGS (maintainer, #517) and
# 10.0.8 (tests/test_netclass_patterns_real_pcbnew.py).
_NETCLASS_LITERAL = {c: "\\" + c for c in "\\.^|?*+()[]"}
_NETCLASS_LITERAL.update({"{": "[{]", "}": "[}]", "$": "[$]"})


def netclass_pattern_for_net(net_name: str) -> str:
    """The netclass pattern that matches *net_name* and nothing else.

    KiCad compiles every netclass pattern as an anchored regular expression
    (``EDA_COMBINED_MATCHER`` with ``CTX_NETCLASS``: ``wxRE_ADVANCED`` wrapped
    in ``^...$``) and, beside it, as an anchored wildcard; a name matches when
    either does. So a raw net name is not an exact match: ``HV+`` also captures
    ``HV`` and ``HVV``, ``/SPI.CLK`` captures ``/SPIxCLK``, ``Net-(R1-Pad1)``
    captures ``Net-R1-Pad1``, and on KiCad 10 every matching class is merged
    into the net's effective class, so clearances change without anyone asking.

    ``re.escape`` is not the answer: KiCad's engine does not read the escaped
    brace pair ``\\{...\\}`` as literal braces, so an overbar name such as
    ``~{RESET}`` escaped that way matches nothing, not even itself. And the
    matcher appends ``$`` only when a pattern does not already end in one, so
    ``FOO\\$`` also matches ``FOO$X``. What matches exactly:

    - a backslash before ``\\ . ^ | ? * + ( ) [ ]``;
    - ``{``, ``}`` and ``$`` as the bracket classes ``[{]``, ``[}]``, ``[$]``;
    - everything else (``-``, ``~``, ``#``, ``&``, ``/``, ``_``, space) as is,
      since KiCad reads those literally.

    Used for the ``netclass_patterns`` record ``assign_net_to_class`` writes,
    for the explicit assignments this loader pushes into ``NET_SETTINGS``, and
    for the in-memory ``SetNetclassPatternAssignment``, so all three agree on
    what a net's own pattern looks like.
    """
    return "".join(_NETCLASS_LITERAL.get(c, c) for c in net_name)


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


# net_settings.classes numeric fields (millimetres) -> NETCLASS setter names.
# Same field vocabulary as commands/routing.py's _NETCLASS_NUMERIC_FIELDS.
_NETCLASS_MM_SETTERS: Tuple[Tuple[str, str], ...] = (
    ("clearance", "SetClearance"),
    ("track_width", "SetTrackWidth"),
    ("via_diameter", "SetViaDiameter"),
    ("via_drill", "SetViaDrill"),
    ("microvia_diameter", "SetuViaDiameter"),
    ("microvia_drill", "SetuViaDrill"),
    ("diff_pair_width", "SetDiffPairWidth"),
    ("diff_pair_gap", "SetDiffPairGap"),
)


def load_project_net_classes(pro_path: Optional[str]) -> Optional[Dict[str, Any]]:
    """Parse ``net_settings`` from a ``.kicad_pro`` into a normalized dict.

    Returns ``None`` when the file does not exist. Raises ``ValueError`` on
    unreadable/unparseable JSON so the caller can surface the reason instead
    of silently exporting without classes.

    Result shape::

        {
          "classes":     [ {name, track_width, clearance, ...}, ... ],
          "patterns":    [ (pattern, netclass), ... ],
          "assignments": { net_name: [class_name, ...], ... },
        }
    """
    if not pro_path or not os.path.isfile(pro_path):
        return None
    try:
        with open(pro_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read project file {pro_path}: {exc}") from exc

    net_settings = data.get("net_settings") or {}

    classes: List[Dict[str, Any]] = [
        cls
        for cls in (net_settings.get("classes") or [])
        if isinstance(cls, dict) and cls.get("name")
    ]

    patterns: List[Tuple[str, str]] = []
    for entry in net_settings.get("netclass_patterns") or []:
        if isinstance(entry, dict) and entry.get("pattern") and entry.get("netclass"):
            patterns.append((str(entry["pattern"]), str(entry["netclass"])))

    # netclass_assignments maps net name -> list of class names (KiCad 9+
    # serialization); tolerate a bare string value as well.
    assignments: Dict[str, List[str]] = {}
    raw_assignments = net_settings.get("netclass_assignments")
    if isinstance(raw_assignments, dict):
        for net, value in raw_assignments.items():
            if isinstance(value, str):
                names = [value]
            elif isinstance(value, (list, tuple)):
                names = [v for v in value if isinstance(v, str)]
            else:
                continue
            if names:
                assignments[str(net)] = names

    return {"classes": classes, "patterns": patterns, "assignments": assignments}


def _apply_numeric_fields(pcbnew_mod: Any, netclass: Any, cls: Dict[str, Any]) -> bool:
    """Set the mm-valued fields present in ``cls`` on a NETCLASS. Returns
    whether any field was applied."""
    changed = False
    for key, setter in _NETCLASS_MM_SETTERS:
        value = cls.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            getattr(netclass, setter)(pcbnew_mod.FromMM(float(value)))
            changed = True
    return changed


def apply_net_classes_to_board(board: Any, settings: Dict[str, Any]) -> Dict[str, Any]:
    """Push parsed project net classes into ``board``'s ``NET_SETTINGS``.

    May raise on a SWIG API mismatch (older KiCad builds); callers wrap this
    and degrade to a warning rather than failing the export.
    """
    import pcbnew

    net_settings = board.GetDesignSettings().m_NetSettings

    applied: List[str] = []
    default_updated = False
    for cls in settings.get("classes", []):
        name = str(cls["name"])
        if name == "Default":
            # The Default class already exists; update it in place so its
            # project-configured width/clearance reach the DSN's default rule.
            default_updated = _apply_numeric_fields(pcbnew, net_settings.GetDefaultNetclass(), cls)
            continue
        netclass = pcbnew.NETCLASS(name)
        _apply_numeric_fields(pcbnew, netclass, cls)
        priority = cls.get("priority")
        if isinstance(priority, int) and not isinstance(priority, bool):
            netclass.SetPriority(priority)
        net_settings.SetNetclass(name, netclass)
        applied.append(name)

    assignment_count = 0
    for pattern, class_name in settings.get("patterns", []):
        net_settings.SetNetclassPatternAssignment(pattern, class_name)
        assignment_count += 1

    # Explicit per-net assignments are expressed as exact-name patterns:
    # SetNetclassLabelAssignment is not callable from Python (its argument is
    # a C++ std::set<wxString>). The name is escaped first, because KiCad reads
    # a pattern as a regular expression and a raw "Net-(D1-Pad2)" would also
    # claim "Net-D1-Pad2" (see netclass_pattern_for_net). Nets assigned
    # multiple classes keep only the last one (same-pattern assignments
    # replace); composite-class merging is not modeled here.
    for net_name, class_names in settings.get("assignments", {}).items():
        for class_name in class_names:
            net_settings.SetNetclassPatternAssignment(
                netclass_pattern_for_net(net_name), class_name
            )
            assignment_count += 1

    if hasattr(net_settings, "ClearAllCaches"):
        net_settings.ClearAllCaches()
    board.SynchronizeNetsAndNetClasses(False)

    return {
        "applied": applied,
        "defaultUpdated": default_updated,
        "assignments": assignment_count,
    }
