"""Via census for a PDN review.

``query_traces`` can return every via. A stitched ground net is thousands of
objects, which is too large to read back. This command returns the census a
review actually uses: how many vias, which drill, which layer span, and how
many go through every copper layer.

The census reads the board through one of two sources: the IPC API
(``summarize_vias_ipc``, a ``kipy`` board in a running KiCad) or the SWIG
board the interface loaded (``ViaSummaryCommands``). KiCad 11 has only the
first; the SWIG source goes away with the rest of the ``pcbnew`` code.
"""

import logging
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from commands.analysis_geom import (
    NM_PER_MM,
    as_int,
    back_copper_id,
    bbox_mm,
    front_copper_id,
    is_via,
    iter_board_items,
    layer_fields,
    no_board,
    point_in,
    xy_mm,
)

logger = logging.getLogger("kicad_interface")

Box = Tuple[float, float, float, float]

# kipy's BoardLayer numbers for the outer copper. They are the protobuf
# contract, so the IPC path does not import kipy to know them.
_IPC_F_CU = 3
_IPC_B_CU = 34


class _Filters:
    """Validated ``summarize_vias`` parameters; built by ``_parse_filters``."""

    def __init__(self) -> None:
        self.error: Optional[Dict[str, Any]] = None
        self.net: Optional[str] = None
        self.start_layer: Optional[str] = None
        self.end_layer: Optional[str] = None
        self.box: Optional[Box] = None
        self.drill_min: Optional[float] = None
        self.drill_max: Optional[float] = None


def _parse_filters(params: Dict[str, Any]) -> _Filters:
    filters = _Filters()
    filters.net = params.get("net")
    start = params.get("startLayer")
    end = params.get("endLayer")
    filters.start_layer = start if isinstance(start, str) and start else None
    filters.end_layer = end if isinstance(end, str) and end else None

    bounding_box = params.get("boundingBox")
    if bounding_box is not None:
        filters.box, message = bbox_mm(bounding_box)
        if message:
            filters.error = {"success": False, "message": message, "errorDetails": message}
            return filters
    try:
        drill_min = params.get("drillMin")
        drill_max = params.get("drillMax")
        filters.drill_min = None if drill_min is None else float(drill_min)
        filters.drill_max = None if drill_max is None else float(drill_max)
    except (TypeError, ValueError):
        filters.error = {
            "success": False,
            "message": "Drill limits must be numbers",
            "errorDetails": "drillMin and drillMax are millimetres",
        }
    return filters


def _name_matches(wanted: Optional[str], fields: Dict[str, Any]) -> bool:
    """True when ``wanted`` is empty or equals the board name or the canonical name."""
    if not wanted:
        return True
    return wanted in (fields.get("name"), fields.get("canonical"))


def _span(start: Dict[str, Any], end: Dict[str, Any], through: bool, count: int) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "start": start.get("name") or start.get("canonical") or "unknown",
        "end": end.get("name") or end.get("canonical") or "unknown",
        "count": count,
        "throughAllCopper": through,
    }
    if "canonical" in start:
        row["canonicalStart"] = start["canonical"]
    if "canonical" in end:
        row["canonicalEnd"] = end["canonical"]
    return row


def _census(rows: Iterable[Dict[str, Any]], filters: _Filters) -> Dict[str, Any]:
    """Count the via rows that pass ``filters``.

    A row has ``net``, ``position`` (millimetre pair or None), ``drillMm``,
    ``start`` and ``end`` (layer name fields plus a hashable ``key``) and
    ``through``.
    """
    drills: Dict[float, int] = {}
    spans: Dict[Tuple[Any, Any, bool], List[Any]] = {}
    via_count = 0
    through_count = 0

    for row in rows:
        if filters.net and row["net"] != filters.net:
            continue
        position = row["position"]
        if filters.box is not None and (
            position is None or not point_in(position[0], position[1], filters.box)
        ):
            continue
        if not _name_matches(filters.start_layer, row["start"]):
            continue
        if not _name_matches(filters.end_layer, row["end"]):
            continue
        drill_mm = row["drillMm"]
        if filters.drill_min is not None and (drill_mm is None or drill_mm < filters.drill_min):
            continue
        if filters.drill_max is not None and (drill_mm is None or drill_mm > filters.drill_max):
            continue

        via_count += 1
        if row["through"]:
            through_count += 1
        if drill_mm is not None:
            drills[drill_mm] = drills.get(drill_mm, 0) + 1
        key = (row["start"]["key"], row["end"]["key"], row["through"])
        if key in spans:
            spans[key][0] += 1
        else:
            spans[key] = [1, row["start"], row["end"]]

    layer_spans = [
        _span(start, end, through, count) for (_, _, through), (count, start, end) in spans.items()
    ]
    layer_spans.sort(key=lambda row: (-row["count"], row["start"], row["end"]))
    return {
        "success": True,
        "viaCount": via_count,
        "throughAllCopperCount": through_count,
        "drillHistogram": [{"drillMm": drill, "count": drills[drill]} for drill in sorted(drills)],
        "layerSpans": layer_spans,
    }


def _run(params: Dict[str, Any], rows: Callable[[], Iterable[Dict[str, Any]]]) -> Dict[str, Any]:
    filters = _parse_filters(params)
    if filters.error:
        return filters.error
    try:
        return _census(rows(), filters)
    except Exception as exc:
        logger.error(f"summarize_vias failed: {exc}")
        return {
            "success": False,
            "message": "Failed to summarize vias",
            "errorDetails": str(exc),
        }


# --------------------------------------------------------------------------
# IPC source (kipy): the path KiCad 11 keeps
# --------------------------------------------------------------------------


def _ipc_layer_fields(board: Any, cache: Dict[int, Dict[str, Any]], layer: Any) -> Dict[str, Any]:
    """Board and canonical name of one IPC layer, asked of KiCad once per layer."""
    from kicad_api.ipc_backend import ipc_layer_name

    number = int(layer)
    fields = cache.get(number)
    if fields is None:
        fields = {"key": number}
        canonical = ipc_layer_name(number)
        if canonical:
            fields["canonical"] = canonical
        try:
            name = board.get_layer_name(number)
        except Exception:
            name = None
        if isinstance(name, str) and name:
            fields["name"] = name
        cache[number] = fields
    return fields


def _ipc_rows(board: Any) -> Iterable[Dict[str, Any]]:
    cache: Dict[int, Dict[str, Any]] = {}
    for via in board.get_vias():
        drill = via.padstack.drill
        start = int(drill.start_layer)
        end = int(drill.end_layer)
        yield {
            "net": via.net.name if via.net is not None else "",
            "position": (via.position.x / NM_PER_MM, via.position.y / NM_PER_MM),
            "drillMm": round(via.drill_diameter / NM_PER_MM, 4),
            "start": _ipc_layer_fields(board, cache, start),
            "end": _ipc_layer_fields(board, cache, end),
            "through": start == _IPC_F_CU and end == _IPC_B_CU,
        }


def summarize_vias_ipc(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """``summarize_vias`` on a ``kipy`` board open in a running KiCad.

    Same parameters and reply as ``ViaSummaryCommands.summarize_vias``.
    """
    return _run(params, lambda: _ipc_rows(board))


# --------------------------------------------------------------------------
# SWIG source (pcbnew): KiCad 10 and older, removed with the SWIG backend
# --------------------------------------------------------------------------


def _call(item: Any, method: str) -> Any:
    fn = getattr(item, method, None)
    if not callable(fn):
        return None
    try:
        return fn()
    except TypeError:
        return None


class ViaSummaryCommands:
    """Read-only via census. Holds the board the interface last loaded."""

    def __init__(self, board: Any) -> None:
        self.board = board

    def summarize_vias(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Count vias. The response is a summary, not a list of via coordinates.

        Filters, all optional: ``net``, ``boundingBox``, ``drillMin``,
        ``drillMax`` (millimetres, inclusive), ``startLayer``, ``endLayer``.
        A layer filter matches the name stored on the board or the canonical
        name (``F.Cu``). A via is through-all-copper when it runs from F.Cu
        to B.Cu.
        """
        if not self.board:
            return no_board()
        return _run(params, self._rows)

    def _rows(self) -> Iterable[Dict[str, Any]]:
        front = front_copper_id()
        back = back_copper_id()
        for item in iter_board_items(self.board, "Tracks"):
            if not is_via(item):
                continue
            name = _call(item, "GetNetname")
            top = as_int(_call(item, "TopLayer"))
            bottom = as_int(_call(item, "BottomLayer"))
            drill_nm = as_int(_call(item, "GetDrillValue"))
            yield {
                "net": name if isinstance(name, str) else None,
                "position": xy_mm(_call(item, "GetPosition")),
                "drillMm": None if drill_nm is None else round(drill_nm / NM_PER_MM, 4),
                "start": {"key": top, **layer_fields(self.board, top)},
                "end": {"key": bottom, **layer_fields(self.board, bottom)},
                "through": top == front and bottom == back,
            }
