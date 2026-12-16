"""Compare every via's net with a reference board.

KiCad can change a via's net when a board is saved, with no error and nothing
for DRC to flag: a via is connected to whatever its net now is, so the board
is self-consistent, just wrong. Seen in practice on KiCad 10:
- a via placed on a net inside a zone of another net took the zone's net on
  save (fixed for ``add_via`` by making it a free via);
- after an autorouter (SES) import, a GND via came back on ISENSE_ADC and two
  VBAT vias came back as GND.
The way to catch it is to compare with a known-good version of the board, via
by via. This module does that comparison on the saved files.

Vias are matched by UUID, then (for the rest) by position and layer pair,
since an import can give vias new UUIDs.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import sexpdata
from utils.sexpr_format import iter_child_offsets, match_paren
from utils.subprocess_flags import windows_no_console_flags

IU_PER_MM = 1_000_000


@dataclass(frozen=True)
class Via:
    uuid: str
    x: int  # internal units (nm)
    y: int
    top: str
    bottom: str
    net: str
    drill: int

    def describe(self) -> Dict[str, Any]:
        return {
            "uuid": self.uuid,
            "position_mm": [self.x / IU_PER_MM, self.y / IU_PER_MM],
            "layers": f"{self.top}-{self.bottom}",
        }


def read_vias(path: str) -> List[Via]:
    """Read saved vias, not the editor's potentially unsaved connectivity."""
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    if not re.match(r"\(kicad_pcb(?=[\s)])", text) or match_paren(text, 0) != len(text) - 1:
        raise ValueError(f"Invalid board: {path}")

    # Skip footprints and filled polygons, which can dwarf the via data.
    wanted = re.compile(r"\(\s*(layers|net|via)(?=[\s)])")
    nets = {0: ""}
    names = {}
    out = []
    for start in iter_child_offsets(text):
        match = wanted.match(text, start)
        if not match:
            continue
        node = sexpdata.loads(text[start : match_paren(text, start) + 1])
        if match[1] == "net":
            if len(node) != 3 or type(node[1]) is not int or type(node[2]) is not str:
                raise ValueError("Invalid legacy net entry")
            nets[node[1]] = node[2]
            continue
        if match[1] == "layers":
            names = {row[1]: row[3] for row in node[1:] if len(row) > 3}
            continue
        fields = {str(row[0]): row[1:] for row in node[1:] if isinstance(row, list) and row}
        values = fields.get("net", [""])
        if len(values) != 1 or type(values[0]) not in (str, int):
            raise ValueError("Via net must be a quoted name or integer code")
        net = values[0]
        if isinstance(net, int):
            if net not in nets:
                raise ValueError(f"Unknown via net code: {net}")
            net = nets[net]
        x, y = fields["at"]
        drill = fields.get("drill", [0])[0]
        for value in (x, y, drill):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Via coordinates and drill must be finite numbers")
        top, bottom = fields["layers"]
        out.append(
            Via(
                uuid=str((fields.get("uuid") or fields["tstamp"])[0]),
                x=round(x * IU_PER_MM),
                y=round(y * IU_PER_MM),
                top=names.get(top, top),
                bottom=names.get(bottom, bottom),
                net=net,
                drill=round(drill * IU_PER_MM),
            )
        )
    return out


def compare_vias(reference: List[Via], current: List[Via]) -> Dict[str, Any]:
    """Pair vias of two boards and report net changes, moves, additions and removals."""
    ref_by_uuid = {v.uuid: v for v in reference}
    pairs: List[Tuple[Via, Via, str]] = []
    unmatched_cur: List[Via] = []
    for v in current:
        r = ref_by_uuid.pop(v.uuid, None)
        if r is not None:
            pairs.append((r, v, "uuid"))
        else:
            unmatched_cur.append(v)
    # Second pass: same place, same layer pair. Several vias stacked at one
    # point are paired in file order.
    ref_by_place: Dict[Tuple[int, int, str, str], List[Via]] = {}
    for r in ref_by_uuid.values():
        ref_by_place.setdefault((r.x, r.y, r.top, r.bottom), []).append(r)
    added: List[Via] = []
    for v in unmatched_cur:
        bucket = ref_by_place.get((v.x, v.y, v.top, v.bottom))
        if bucket:
            pairs.append((bucket.pop(0), v, "position"))
        else:
            added.append(v)
    removed = [r for bucket in ref_by_place.values() for r in bucket]

    net_changed = []
    moved = []
    transitions: Counter = Counter()
    for r, v, how in pairs:
        if r.net != v.net:
            entry = v.describe()
            entry.update({"reference_net": r.net, "board_net": v.net, "matched_by": how})
            net_changed.append(entry)
            transitions[f"{r.net or '<no net>'} -> {v.net or '<no net>'}"] += 1
        if how == "uuid" and (r.x, r.y) != (v.x, v.y):
            entry = v.describe()
            entry["moved_from_mm"] = [r.x / IU_PER_MM, r.y / IU_PER_MM]
            moved.append(entry)

    def listing(vias: List[Via]) -> List[Dict[str, Any]]:
        return [dict(v.describe(), net=v.net) for v in vias]

    return {
        "vias_reference": len(reference),
        "vias_board": len(current),
        "vias_compared": len(pairs),
        "net_changed_count": len(net_changed),
        "net_changed": net_changed,
        "net_transitions": dict(transitions),
        "moved_count": len(moved),
        "moved": moved,
        "added_count": len(added),
        "added": listing(added),
        "removed_count": len(removed),
        "removed": listing(removed),
    }


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
    )


def reference_file(board_path: str, reference: str, tmpdir: str) -> Tuple[Optional[str], str]:
    """Resolve *reference* to a readable board file.

    An existing path is used as is. Anything else is taken as a git revision
    (``HEAD``, ``HEAD~1``, a sha, a tag) of the same board file, written to
    *tmpdir*. Returns (path or None, description or error).

    The revision never reaches git as a bare argument: a value starting with
    ``-`` is refused outright (``--output=X`` would make ``git show`` write
    ``X``, and this tool is read-only), and what remains is resolved with
    ``git rev-parse --verify --end-of-options <ref>^{commit}`` to a commit sha
    before ``git show <sha>:<path>`` reads the file.
    """
    if os.path.isfile(reference):
        return reference, f"file {reference}"
    if not reference or reference.startswith("-"):
        return None, (
            f"'{reference}' is not a file and cannot be a git revision: a reference "
            "must not be empty or start with '-' (git would read it as an option)"
        )
    board = Path(board_path).resolve()
    top = _git(board.parent, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return None, (
            f"'{reference}' is not a file, and {board.parent} is not in a git repository, "
            "so it cannot be read as a revision"
        )
    rel = board.relative_to(Path(top.stdout.strip()).resolve()).as_posix()
    resolved = _git(
        board.parent,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{reference}^{{commit}}",
    )
    if resolved.returncode != 0 or not resolved.stdout.strip():
        return None, (
            f"'{reference}' is not a file and git does not know it as a commit: "
            f"{resolved.stderr.strip() or 'no such revision'}"
        )
    sha = resolved.stdout.strip()
    shown = subprocess.run(
        ["git", "-C", str(board.parent), "show", f"{sha}:{rel}"],
        capture_output=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
    )
    if shown.returncode != 0:
        return None, (
            f"git could not read {rel} at '{reference}' ({sha[:12]}): "
            f"{shown.stderr.decode('utf-8', 'replace').strip()}"
        )
    out = Path(tmpdir) / board.name
    out.write_bytes(shown.stdout)
    return str(out), f"git {reference}:{rel}"


def audit_via_nets(board_path: str, reference: str) -> Dict[str, Any]:
    """Compare the vias of the saved board at *board_path* with *reference*."""
    if not os.path.isfile(board_path):
        return {"success": False, "message": f"Board file not found: {board_path}"}
    with tempfile.TemporaryDirectory(prefix="via-audit-") as tmp:
        ref_path, ref_desc = reference_file(board_path, reference, tmp)
        if ref_path is None:
            return {"success": False, "message": f"Failed to read the reference: {ref_desc}"}
        try:
            ref_vias = read_vias(ref_path)
        except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
            return {"success": False, "message": f"Failed to read {ref_desc}: {exc}"}
    try:
        cur_vias = read_vias(board_path)
    except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
        return {"success": False, "message": f"Failed to read {board_path}: {exc}"}
    result = compare_vias(ref_vias, cur_vias)
    n = result["net_changed_count"]
    summary = (
        f"{n} via(s) changed net since the reference"
        + (
            ": " + ", ".join(f"{k} ({c})" for k, c in result["net_transitions"].items())
            if n
            else ""
        )
        + f". {result['vias_compared']} compared, {result['added_count']} added, "
        f"{result['removed_count']} removed, {result['moved_count']} moved."
    )
    return {"success": True, "message": summary, "reference": ref_desc, **result}
