"""Per-net display overrides are project settings, not net class colors."""

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

from utils.project_settings_guard import require_unlocked_files, write_project_json_atomic
from utils.sexpr_format import iter_child_offsets, match_paren, unescape_sexpr_string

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
    pro_path: Optional[str], net_name: str, kicad_rgb: Optional[str], *, check_target=None
) -> Dict[str, Any]:
    """Read/modify/write ``pro_path`` so a net's color override survives a
    reload. Returns ``{"persisted": bool, "projectFile"?: str, "warning"?: str}``.
    Never raises. The write is atomic (temp file + ``os.replace``).
    """
    if not pro_path:
        return {"persisted": False, "warning": "no .kicad_pro project file found"}
    try:
        project = Path(pro_path)
        board = project.with_suffix(".kicad_pcb")

        def guard():
            if board.is_symlink() or project.is_symlink():
                raise ValueError("Use the original board and project, not symlinks")
            require_unlocked_files(board, project, project.with_suffix(".kicad_sch"))

        guard()
        before = project.read_bytes()
        data = json.loads(before)
        settings = data.get("net_settings")
        if settings is not None:
            colors = settings.get("net_colors")
            if colors is not None and not isinstance(colors, dict):
                raise ValueError("Invalid net_colors map")
        apply_net_color_to_project_settings(data, net_name, kicad_rgb)

        def revalidate():
            if check_target is not None:
                check_target()
            if project.read_bytes() != before:
                raise ValueError("Project changed while editing the net color")
            guard()

        write_project_json_atomic(pro_path, data, before_replace=revalidate)
        return {"persisted": True, "projectFile": pro_path}
    except Exception as exc:
        return {"persisted": False, "warning": f"could not persist net color to {pro_path}: {exc}"}


_NET = re.compile(r'\(\s*net\s+(?:\d+\s+)?"((?:[^"\\]|\\.)*)"\s*\)')
_ITEM = re.compile(r"\(\s*(segment|arc|via|zone|footprint|pad|gr_\w+)(?=\s)")


def _saved_net(text, name):
    """Read legacy declarations and KiCad 11 named board-item nets, not labels."""
    text = text.strip()
    if not re.match(r"\(kicad_pcb\s", text) or match_paren(text, 0) != len(text) - 1:
        raise ValueError("Invalid saved PCB")

    def named(block, offset):
        match = _NET.match(block, offset)
        return bool(match and unescape_sexpr_string(match[1]) == name)

    for start in iter_child_offsets(text):
        if named(text, start):
            return True
        item = _ITEM.match(text, start)
        if not item:
            continue
        block = text[start : match_paren(text, start) + 1]
        for offset in iter_child_offsets(block):
            if item[1] != "footprint":
                if named(block, offset):
                    return True
            elif _ITEM.match(block, offset):
                child = block[offset : match_paren(block, offset) + 1]
                if any(named(child, i) for i in iter_child_offsets(child)):
                    return True
    return False


def set_color(params, board_path, *, loaded=None, check_target=None):
    if not board_path:
        return {
            "success": False,
            "message": "No board is loaded",
            "errorDetails": "Provide boardPath or load a board first",
        }
    name = params.get("net")
    clear = params.get("clear", False)
    if not isinstance(name, str) or not name:
        return {
            "success": False,
            "message": "Missing net name",
            "errorDetails": "net parameter is required",
        }
    if not isinstance(clear, bool):
        return {"success": False, "message": "clear must be a boolean"}
    try:
        rgb = None if clear else _hex_to_kicad_rgb(params.get("color") or "")
    except (ValueError, AttributeError) as exc:
        return {"success": False, "message": "Invalid color", "errorDetails": str(exc)}
    try:
        path = Path(board_path)
        if path.suffix != ".kicad_pcb" or path.is_symlink():
            raise ValueError("Expected an original .kicad_pcb path")
        if loaded is not None:
            found = loaded.GetNetInfo().NetsByName().has_key(name)
        else:
            source = path.read_bytes()
            found = _saved_net(source.decode("utf-8-sig"), name)
        if not found:
            return {
                "success": False,
                "message": f"Net not found: {name}",
                "errorDetails": f"'{name}' does not exist on the board",
            }

        def check():
            if check_target:
                check_target()
            if loaded is None and path.read_bytes() != source:
                raise ValueError("Saved board changed during net color edit")

        result = persist_net_color_to_project(
            str(path.with_suffix(".kicad_pro")), name, rgb, check_target=check
        )
        if not result["persisted"]:
            raise ValueError(result["warning"])
        return {
            "success": True,
            "message": (
                f"Cleared color for net: {name}" if clear else f"Set color for net {name} to {rgb}"
            ),
            "net": name,
            "color": rgb,
            **result,
        }
    except Exception as exc:
        return {"success": False, "message": "Failed to set net color", "errorDetails": str(exc)}
