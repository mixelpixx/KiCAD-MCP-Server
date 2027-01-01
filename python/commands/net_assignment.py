"""Persist one explicit net membership in a closed KiCad project."""

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

from utils.project_netclasses import (
    apply_net_assignment_to_project_settings,
    netclass_pattern_for_net,
)
from utils.project_settings_guard import require_unlocked_files, write_project_json_atomic
from utils.sexpr_format import iter_child_offsets, match_paren, unescape_sexpr_string

_NET = re.compile(r'\(\s*net\s+(?:\d+\s+)?"((?:[^"\\]|\\.)*)"\s*\)')
_ITEM = re.compile(r"\(\s*(segment|arc|via|zone|footprint|pad|gr_\w+|fp_\w+)(?=\s)")


def _resolve(text, name):
    """KiCad 10 declares numbered nets; KiCad 11 names them on copper items."""
    root = text.strip()
    if not re.match(r"\(kicad_pcb\s", root) or match_paren(root, 0) != len(root) - 1:
        raise ValueError("Invalid PCB document")

    def names(block, depth):
        for start in iter_child_offsets(block):
            match = _NET.match(block, start)
            if match:
                yield unescape_sexpr_string(match[1])
            elif depth:
                item = _ITEM.match(block, start)
                if item:
                    child = block[start : match_paren(block, start) + 1]
                    yield from names(child, 1 if depth == 2 and item[1] == "footprint" else 0)

    nets = set(names(root, 2))
    if name not in nets and not name.startswith("/") and "/" + name in nets:
        name = "/" + name
    if name not in nets:
        raise ValueError(f"Net not found: {name}")
    # KiCad also runs the regex literal through a wildcard matcher. There
    # only * and ? are special: /P[$] matches the actual net named /P[$].
    # Escape '[' for Python's fnmatch, which otherwise treats [] as a set.
    wildcard = netclass_pattern_for_net(name).replace("[", "[[]")
    for candidate in nets:
        if candidate != name and fnmatchcase(candidate, wildcard):
            raise ValueError(f"Pattern for {name} also matches {candidate}; no assignment made")
    return name


def _validate(settings, net, name):
    classes = settings["classes"]
    if not isinstance(classes, list) or sum(c["name"] == name for c in classes) != 1:
        raise ValueError(f"Net class not found or ambiguous: {name}")
    assignments = settings.get("netclass_assignments")
    if assignments is not None:
        if not isinstance(assignments, dict):
            raise ValueError("Invalid netclass_assignments map")
        previous = assignments.get(net, [])
        if not isinstance(previous, list) or len(previous) > 1:
            raise ValueError("Refusing to overwrite an invalid or composite membership")
    patterns = settings.get("netclass_patterns")
    if patterns is None:
        return
    if not isinstance(patterns, list):
        raise ValueError("Invalid netclass_patterns list")
    # The legacy helper also migrates raw or re.escape patterns. Without the
    # loaded project we cannot distinguish those from intentional user rules.
    literal = netclass_pattern_for_net(net)
    matches = 0
    for entry in patterns:
        pattern = entry["pattern"]
        if not isinstance(pattern, str) or not isinstance(entry["netclass"], str):
            raise ValueError("Invalid net class pattern")
        if pattern == literal:
            matches += 1
        elif pattern in (net, re.escape(net)):
            raise ValueError("Ambiguous existing pattern; review it in Board Setup first")
    if matches > 1:
        raise ValueError("Multiple existing patterns for this net")


def assign_saved(params, check_closed):
    path = Path(params["boardPath"])
    project = path.with_suffix(".kicad_pro")
    name = params.get("netClass")
    net = params.get("net")
    if not all(isinstance(s, str) and s.strip() and "\0" not in s for s in (name, net)):
        raise ValueError("net and netClass are both required")
    if "pcbPath" in params and Path(params["pcbPath"]).resolve() != path.resolve():
        raise ValueError("Conflicting board paths")

    def guard():
        check_closed(path)
        if (
            path.suffix != ".kicad_pcb"
            or not path.is_file()
            or path.is_symlink()
            or not project.is_file()
            or project.is_symlink()
        ):
            raise ValueError("Expected an existing .kicad_pcb and matching project, not symlinks")
        require_unlocked_files(path, project, path.with_suffix(".kicad_sch"))

    guard()
    pcb = path.read_bytes()
    text = pcb.decode("utf-8-sig")
    net = _resolve(text, net)
    before = project.read_bytes()
    data = json.loads(before)
    _validate(data["net_settings"], net, name)
    apply_net_assignment_to_project_settings(data, net, name)

    def revalidate():
        if path.read_bytes() != pcb:
            raise ValueError("Board changed during assignment")
        guard()
        if project.read_bytes() != before:
            raise ValueError("Project changed during assignment")

    write_project_json_atomic(str(project), data, before_replace=revalidate)
    return dict(
        success=True,
        message=f"Assigned net {net} to class {name}",
        net=net,
        netClass=name,
        persisted=True,
        projectFile=str(project),
        _backend="file",
        _realtime=False,
    )
