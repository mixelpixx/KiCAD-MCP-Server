"""Show the place of a schematic edit in the open Schematic Editor.

A Schematic Editor started on its own listens on 127.0.0.1:4243 for KiCad's
cross-probing messages. ``$PART: "R1"`` selects a symbol, centres the view on
it and zooms, as clicking the part in the PCB editor does.

Editors opened from the project manager have no such port. There the part is
selected in the PCB editor over the IPC API, and KiCad itself moves the
schematic along. That needs the PCB editor open. Only views and the selection
change.

    python schematic_focus.py R1 [project name]
"""

from __future__ import annotations

import glob
import os
import re
import socket
import sys
import tempfile
from collections import Counter
from typing import List, Optional, Tuple

SCHEMATIC_PORT = 4243

_ITEM = re.compile(r"^\t\((\w+)")
_REFERENCE = re.compile(r'\(property "Reference" "((?:[^"\\]|\\.)*)"')
_AT = re.compile(r"\(at (-?[\d.]+) (-?[\d.]+)")
_XY = re.compile(r"\(xy (-?[\d.]+) (-?[\d.]+)\)")


def show_part(reference: str, project: Optional[str] = None, port: int = SCHEMATIC_PORT) -> bool:
    """Zoom the open editors to a part. False when KiCad cannot be asked.

    *project* is the name of the project's files without extension.
    """
    if not reference or not re.fullmatch(r"[^\s\"$]+", reference):
        return False
    return _show_in_schematic(reference, port) or bool(
        project and _show_on_board(reference, project)
    )


def _show_on_board(reference: str, project: str) -> bool:
    """Select a footprint in the PCB editor of this project and zoom to it."""
    try:
        from kipy import KiCad
    except ImportError:
        return False
    for path in glob.glob(os.path.join(tempfile.gettempdir(), "kicad", "api*.sock")):
        try:
            kicad = KiCad(socket_path=f"ipc://{path}", timeout_ms=3000)
            board = kicad.get_board()
            if board.name != f"{project}.kicad_pcb":
                continue
            for footprint in board.get_footprints():
                if footprint.reference_field.text.value == reference:
                    board.clear_selection()
                    board.add_to_selection([footprint])
                    kicad.run_action("common.Control.zoomFitSelection")
                    return True
        except Exception:  # nosec B112
            # A closed KiCad leaves its socket behind, and one without a board
            # answers with an error: try the next.
            continue
    return False


def _show_in_schematic(reference: str, port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as conn:
            conn.sendall(f'$PART: "{reference}"'.encode("utf-8"))
        return True
    except OSError:
        return False


def _items(text: str) -> List[str]:
    """Top-level items of a schematic in KiCad's own layout (one tab deep)."""
    items: List[List[str]] = []
    for line in text.splitlines():
        if _ITEM.match(line):
            items.append([line])
        elif items and line.startswith(("\t\t", "\t)")):
            items[-1].append(line)
    return ["\n".join(lines) for lines in items]


def _kind(item: str) -> str:
    match = _ITEM.match(item)
    return match.group(1) if match else ""


def _part(item: str) -> Optional[Tuple[str, float, float]]:
    """(reference, x, y) of a placed part; power symbols (#PWR01) are left out."""
    if _kind(item) != "symbol":
        return None
    reference, at = _REFERENCE.search(item), _AT.search(item)
    if not reference or not at or reference.group(1).startswith("#"):
        return None
    return reference.group(1), float(at.group(1)), float(at.group(2))


def changed_part(before: str, after: str) -> Optional[str]:
    """Reference of the part to look at for the difference of two schematics.

    The changed part itself, or for a wire, label or other item the part
    nearest to it. None when nothing drawn changed.
    """
    old, new = _items(before), _items(after)
    added = list((Counter(new) - Counter(old)).elements())
    removed = list((Counter(old) - Counter(new)).elements())
    parts = [p for p in map(_part, new) if p]
    names = {p[0] for p in parts}
    for item in added + removed:
        part = _part(item)
        if part and part[0] in names:
            return part[0]
    for item in added + removed:
        if _kind(item) in ("lib_symbols", "sheet_instances", "title_block"):
            continue
        points = _XY.findall(item) or _AT.findall(item)[:1]
        if points and parts:
            x = sum(float(p[0]) for p in points) / len(points)
            y = sum(float(p[1]) for p in points) / len(points)
            return min(parts, key=lambda p: (p[1] - x) ** 2 + (p[2] - y) ** 2)[0]
    return None


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: schematic_focus.py <reference> [project name]")
    print("shown" if show_part(*sys.argv[1:]) else "no open editor could be asked")
