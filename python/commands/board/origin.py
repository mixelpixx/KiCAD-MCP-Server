"""Board commands: set/get the auxiliary (drill/place) and grid origins.

The aux origin is the datum consumed by export_drill's drillOrigin:"plot"
option and by plot exports' useAuxOrigin.

Two paths:

* **IPC** (``set_board_origin_ipc`` / ``get_board_origin_ipc``): the board
  open in a running KiCad, through kipy's ``Board.get_origin`` /
  ``set_origin``. The change shows in the editor and reaches the file on
  KiCad's next save.
* **File** (``BoardOriginCommands``): edits the ``(setup ...)`` section of
  the .kicad_pcb as text. KiCad stores the origins as
  ``(aux_axis_origin X Y)`` and ``(grid_origin X Y)`` in millimetres and
  leaves out an origin at (0, 0). No pcbnew: KiCad 11 has no SWIG bindings.
"""

import logging
import os
import re
import stat
import tempfile
from contextlib import suppress
from typing import Any, Dict, Optional, Tuple

from utils.paren_match import match_paren

logger = logging.getLogger("kicad_interface")

_UNIT_FACTORS = {
    "mm": 1000000,
    "mil": 25400,
    "inch": 25400000,
}

_VALID_TYPES = ("aux", "grid", "both")

# The (setup ...) token for each origin.
_TOKENS = {"aux": "aux_axis_origin", "grid": "grid_origin"}

_NUMBER = r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"

_LABELS = {"aux": "aux origin", "grid": "grid origin", "both": "aux and grid origins"}


def _failure(message: str) -> Dict[str, Any]:
    return {"success": False, "message": message}


def _origin_request(params: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """The origin type and the point in nanometres, or an error reply."""
    origin_type = params.get("type", "aux")
    if origin_type not in _VALID_TYPES:
        return _failure(f"type must be one of: {', '.join(_VALID_TYPES)}"), {}

    x = params.get("x")
    y = params.get("y")
    if x is None or y is None:
        return _failure("x and y are required"), {}
    try:
        x = float(x)
        y = float(y)
    except (TypeError, ValueError, OverflowError):
        return _failure("x and y must be numeric"), {}

    unit = params.get("unit", "mm")
    if unit not in _UNIT_FACTORS:
        return _failure(f"unit must be one of: {', '.join(_UNIT_FACTORS)}"), {}
    factor = _UNIT_FACTORS[unit]
    try:
        x_nm, y_nm = round(x * factor), round(y * factor)
    except (ValueError, OverflowError):
        return _failure("x and y must be finite after conversion to nanometres"), {}
    if not all(-(2**31) <= nm < 2**31 for nm in (x_nm, y_nm)):
        return _failure("x and y must fit KiCad's signed 32-bit nanometre range"), {}
    return None, {"type": origin_type, "x_nm": x_nm, "y_nm": y_nm}


def _kinds(origin_type: str) -> Tuple[str, ...]:
    return ("aux", "grid") if origin_type == "both" else (origin_type,)


def _set_reply(request: Dict[str, Any], message: str) -> Dict[str, Any]:
    return {
        "success": True,
        "message": message,
        "origin": {
            "type": request["type"],
            "x": request["x_nm"] / 1000000.0,
            "y": request["y_nm"] / 1000000.0,
            "unit": "mm",
        },
    }


# --------------------------------------------------------------------------
# File path: the (setup ...) section of the .kicad_pcb
# --------------------------------------------------------------------------


def _mm_text(nm: int) -> str:
    """Millimetres as KiCad writes them: no trailing zeros, no exponent."""
    text = f"{nm / 1000000.0:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _depth_at(text: str, index: int) -> int:
    """Open-paren depth just before ``index``, or -1 inside a quoted string."""
    depth = 0
    in_string = False
    i = 0
    while i < index:
        ch = text[i]
        if in_string:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    return -1 if in_string else depth


def _board_root(text: str) -> Optional[Tuple[int, int]]:
    """Inclusive span of the ``(kicad_pcb ...)`` list, or None for any other file."""
    stripped = text.removeprefix("\ufeff").lstrip()
    if not stripped.startswith("(kicad_pcb") or stripped[len("(kicad_pcb")] not in " \t\r\n)":
        return None
    start = len(text) - len(stripped)
    end = match_paren(text, start)
    return (start, end) if end > 0 else None


def _setup_span(text: str, root: Tuple[int, int]) -> Optional[Tuple[int, int]]:
    """Inclusive span of the board's top-level ``(setup ...)``."""
    for match in re.finditer(r"\(setup(?=[\s)])", text):
        start = match.start()
        if start > root[1]:
            break
        if _depth_at(text, start) == 1:
            end = match_paren(text, start)
            return (start, end) if end > 0 else None
    return None


def _setup_child(setup: str, pattern: str) -> Optional[re.Match]:
    for match in re.finditer(pattern, setup):
        if _depth_at(setup, match.start()) == 1:
            return match
    return None


def _find_origin(setup: str, kind: str) -> Optional[re.Match]:
    token = _TOKENS[kind]
    return _setup_child(setup, r"\(" + token + r"\s+" + _NUMBER + r"\s+" + _NUMBER + r"\s*\)")


def _read_origins(text: str) -> Optional[Dict[str, Dict[str, float]]]:
    """Both origins in mm from board text, or None when it is not a board."""
    root = _board_root(text)
    if root is None:
        return None
    origins = {kind: {"x": 0.0, "y": 0.0} for kind in _TOKENS}
    span = _setup_span(text, root)
    if span is None:
        return origins
    setup = text[span[0] : span[1] + 1]
    for kind in _TOKENS:
        found = _find_origin(setup, kind)
        if found:
            origins[kind] = {"x": float(found.group(1)), "y": float(found.group(2))}
    return origins


def _write_origin(text: str, kind: str, x_nm: int, y_nm: int) -> Optional[str]:
    """Board text with one origin set, or None when the text is not a board."""
    root = _board_root(text)
    if root is None:
        return None
    newline = "\r\n" if "\r\n" in text else "\n"
    entry = f"({_TOKENS[kind]} {_mm_text(x_nm)} {_mm_text(y_nm)})"

    span = _setup_span(text, root)
    if span is None:
        close = root[1]
        return (
            text[:close]
            + f"{newline}\t(setup{newline}\t\t{entry}{newline}\t){newline}"
            + text[close:]
        )

    start, end = span
    setup = text[start : end + 1]
    existing = _find_origin(setup, kind)
    if existing:
        setup = setup[: existing.start()] + entry + setup[existing.end() :]
    else:
        # KiCad writes the origins just before (pcbplotparams ...).
        grid = _find_origin(setup, "grid") if kind == "aux" else None
        following = grid or _setup_child(setup, r"\(pcbplotparams(?=[\s)])")
        anchor = following.start() if following else -1
        line = setup.rfind("\n", 0, anchor) + 1 if anchor >= 0 else 0
        if anchor >= 0 and line > 0 and setup[line:anchor].strip() == "":
            setup = setup[:line] + setup[line:anchor] + entry + newline + setup[line:]
        elif grid:
            setup = setup[:anchor] + entry + " " + setup[anchor:]
        else:
            close = len(setup) - 1
            setup = setup[:close].rstrip() + f"{newline}\t\t{entry}{newline}\t" + setup[close:]
    return text[:start] + setup + text[end + 1 :]


def _write_board_text(path: str, text: str) -> None:
    """Replace the board file in one step, keeping its line endings."""
    mode = stat.S_IMODE(os.stat(path).st_mode)
    temporary = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", dir=os.path.dirname(path), delete=False
    )
    try:
        with temporary:
            temporary.write(text)
        os.chmod(temporary.name, mode)
        os.replace(temporary.name, path)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(temporary.name)
        raise


# --------------------------------------------------------------------------
# IPC path: the board open in a running KiCad (kipy)
# --------------------------------------------------------------------------


def _ipc_origin_types() -> Dict[str, Any]:
    from kipy.proto.board.board_commands_pb2 import BoardOriginType

    return {"aux": BoardOriginType.BOT_DRILL, "grid": BoardOriginType.BOT_GRID}


def set_board_origin_ipc(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """``set_board_origin`` on a kipy board open in KiCad."""
    error, request = _origin_request(params)
    if error:
        return error
    changed = None
    try:
        from kipy.geometry import Vector2

        types = _ipc_origin_types()
        point = Vector2.from_xy(request["x_nm"], request["y_nm"])
        for kind in _kinds(request["type"]):
            board.set_origin(types[kind], point)
            changed = kind
    except Exception as e:
        logger.error(f"IPC set_board_origin failed: {e}")
        if changed is not None:
            return _failure(
                f"The {_LABELS[changed]} was already changed. "
                f"The {_LABELS[kind]} could not be confirmed: {e}. "
                "Check the live values before retrying."
            )
        return _failure(f"set_board_origin failed: {e}")
    return _set_reply(
        request,
        f"Set {_LABELS[request['type']]} on the board open in KiCad. "
        "Not saved yet. Explicitly save the board (save_project) before closing KiCad.",
    )


def get_board_origin_ipc(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """``get_board_origin`` on a kipy board open in KiCad."""
    try:
        types = _ipc_origin_types()
        aux = board.get_origin(types["aux"])
        grid = board.get_origin(types["grid"])
    except Exception as e:
        logger.error(f"IPC get_board_origin failed: {e}")
        return _failure(f"get_board_origin failed: {e}")
    return {
        "success": True,
        "aux": {"x": aux.x / 1000000.0, "y": aux.y / 1000000.0},
        "grid": {"x": grid.x / 1000000.0, "y": grid.y / 1000000.0},
        "unit": "mm",
    }


class BoardOriginCommands:
    """File-based handlers for the board's aux/grid origins."""

    def set_board_origin(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Set the auxiliary (drill/place) origin and/or grid origin in a
        .kicad_pcb file."""
        try:
            board_path = params.get("boardPath")
            if not board_path:
                return _failure("boardPath is required")
            if os.path.islink(board_path):
                return _failure(
                    "boardPath is a symlink. Use the actual board file path to write origins."
                )
            if not os.path.isfile(board_path):
                return _failure(f"Board file not found: {board_path}")

            error, request = _origin_request(params)
            if error:
                return error

            with open(board_path, encoding="utf-8", newline="") as handle:
                text = handle.read()
            for kind in _kinds(request["type"]):
                updated = _write_origin(text, kind, request["x_nm"], request["y_nm"])
                if updated is None:
                    return _failure(f"Not a KiCad board file: {board_path}")
                text = updated
            _write_board_text(board_path, text)

            label = _LABELS[request["type"]]
            x_mm = request["x_nm"] / 1000000.0
            y_mm = request["y_nm"] / 1000000.0
            logger.info(f"Set {label} to ({x_mm}, {y_mm}) mm in {board_path}")
            return _set_reply(
                request,
                f"Set {label} to ({x_mm}, {y_mm}) mm in "
                f"{os.path.basename(board_path)}. Note: if this board is "
                f"open in the KiCad GUI, a later GUI save will overwrite "
                f"this file-based edit.",
            )
        except Exception as e:
            import traceback

            logger.error(f"set_board_origin failed: {e}")
            return {
                "success": False,
                "message": f"set_board_origin failed: {e}",
                "errorDetails": traceback.format_exc(),
            }

    def get_board_origin(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Read back the aux and grid origins of a .kicad_pcb in mm."""
        try:
            board_path = params.get("boardPath")
            if not board_path:
                return _failure("boardPath is required")
            if not os.path.isfile(board_path):
                return _failure(f"Board file not found: {board_path}")

            with open(board_path, encoding="utf-8") as handle:
                origins = _read_origins(handle.read())
            if origins is None:
                return _failure(f"Not a KiCad board file: {board_path}")
            return {"success": True, **origins, "unit": "mm"}
        except Exception as e:
            import traceback

            logger.error(f"get_board_origin failed: {e}")
            return {
                "success": False,
                "message": f"get_board_origin failed: {e}",
                "errorDetails": traceback.format_exc(),
            }
