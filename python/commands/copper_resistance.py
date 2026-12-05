"""analyze_copper_resistance and check_track_widths.

``analyze_copper_resistance`` collects one net's copper from the board (tracks,
arcs, vias, pads and zone fills on every copper layer), hands it to the pure
solver in ``utils.copper_resistance`` and reports the DC resistance between
pairs of pads. ``check_track_widths`` lists the track widths of each net, so a
net routed in two widths (a neck-down) stands out.
"""

import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pcbnew
from commands.analysis_geom import canonical_layer_name, is_via, user_layer_name
from commands.stackup import read_stackup_text
from utils.board_nets import (
    board_file_name,
    board_net_names,
    board_pad_nets,
    resolve_net_name,
    resolve_net_or_pad,
)

# utils.copper_resistance needs numpy and scipy. It is imported when a solve
# runs, so a Python without them still starts the server and every other tool.

DEFAULT_CELL_MM = 0.1
PLATING_UM = 25.0
REFERENCE_TEMP_C = 20.0  # RHO_CU in utils.copper_resistance is at this temperature
ALPHA_CU = 0.00393  # 1/K, temperature coefficient of copper resistance near 20 C
Polygon = Sequence[Sequence[Tuple[float, float]]]

logger = logging.getLogger("kicad_interface")

DEFAULT_COPPER_M = 35e-6
DEFAULT_BOARD_M = 1.6e-3
MAX_ERROR_NM = 5000  # polygon approximation of arcs and round ends


def _failure(message: str, details: str) -> Dict[str, Any]:
    return {"success": False, "message": message, "errorDetails": details}


def _mm(nm: Any) -> float:
    return float(nm) / 1e6


class InvalidParameter(ValueError):
    """A caller-supplied number that cannot be used."""


def _number(value: Any, what: str, default: float, minimum: Optional[float] = 0.0) -> float:
    """*value* as a finite float, *default* when it is None.

    ``minimum`` is exclusive: the value must be greater than it. The zod schema
    already checks these, but the Python worker can be called directly.
    """
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidParameter(f"{what} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise InvalidParameter(f"{what} must be finite, got {value!r}")
    if minimum is not None and number <= minimum:
        raise InvalidParameter(f"{what} must be greater than {minimum:g}, got {value!r}")
    return number


def _copper_override(raw: Any) -> Dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InvalidParameter(
            f'copperUm must map layer names to um, e.g. {{"F.Cu": 70}}, got {raw!r}'
        )
    return {str(layer): _number(um, f"copperUm[{layer!r}]", 0.0) for layer, um in raw.items()}


def resistance_at(r20: float, temp_c: float) -> float:
    """Copper resistance at *temp_c* from its value at 20 C (linear, alpha 0.00393/K)."""
    return r20 * (1.0 + ALPHA_CU * (temp_c - REFERENCE_TEMP_C))


def polyset_polygons(polyset: Any) -> List[Polygon]:
    """``SHAPE_POLY_SET`` -> ``[[outline, hole, ...], ...]`` in mm."""

    def ring(chain: Any) -> List[Tuple[float, float]]:
        pts = []
        for k in range(chain.PointCount()):
            p = chain.CPoint(k)
            pts.append((_mm(p.x), _mm(p.y)))
        return pts

    out: List[Polygon] = []
    for i in range(polyset.OutlineCount()):
        rings = [ring(polyset.Outline(i))]
        for j in range(polyset.HoleCount(i)):
            rings.append(ring(polyset.Hole(i, j)))
        if len(rings[0]) >= 3:
            out.append(rings)
    return out


def item_polygons(item: Any, layer_id: int) -> List[Polygon]:
    """The copper of a track, via or pad on one layer, as polygons in mm."""
    polyset = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(polyset, layer_id, 0, MAX_ERROR_NM, pcbnew.ERROR_INSIDE)
    return polyset_polygons(polyset)


def copper_layers(board: Any) -> List[Tuple[int, str]]:
    """``[(layer id, canonical name)]`` of the board's copper layers, top to bottom."""
    ids = list(board.GetEnabledLayers().CuStack())
    out: List[Tuple[int, str]] = []
    for layer_id in ids:
        name = canonical_layer_name(board, int(layer_id)) or str(board.GetLayerName(layer_id))
        out.append((int(layer_id), name))
    return out


def stackup_thicknesses(
    board: Any, names: Sequence[str]
) -> Tuple[List[float], List[float], List[str]]:
    """Copper thickness per layer and dielectric gap between layers (m), from the
    board file's ``(stackup ...)``; defaults (35 um, board thickness split evenly)
    with a note when the stack-up is missing or doesn't match the layers."""
    notes: List[str] = []
    path = board_file_name(board)
    rows: List[Dict[str, Any]] = []
    if path and Path(path).is_file():
        try:
            parsed = read_stackup_text(board, Path(path).read_text(encoding="utf-8"))
            if parsed.get("success"):
                rows = parsed.get("layers") or []
        except OSError:
            rows = []
    copper: Dict[str, float] = {}
    gaps: List[float] = []
    gap = 0.0
    for row in rows:
        if row.get("type") == "copper":
            thickness = row.get("thicknessMm")
            if copper:
                gaps.append(gap / 1000)
            copper[str(row.get("canonical"))] = (
                float(thickness) / 1000 if isinstance(thickness, (int, float)) else DEFAULT_COPPER_M
            )
            gap = 0.0
        elif row.get("type") == "dielectric" and isinstance(row.get("thicknessMm"), (int, float)):
            gap += float(row["thicknessMm"])
    if list(copper) == list(names) and all(g > 0 for g in gaps):
        return [copper[n] for n in names], gaps, notes
    board_m = DEFAULT_BOARD_M
    try:
        board_m = board.GetDesignSettings().GetBoardThickness() / 1e9
        if not isinstance(board_m, float) or board_m <= 0:
            board_m = DEFAULT_BOARD_M
    except Exception:
        board_m = DEFAULT_BOARD_M
    notes.append(
        "no usable stack-up in the board file: 35 um copper on every layer and the "
        f"{board_m * 1000:g} mm board split evenly between layers"
    )
    count = max(1, len(names) - 1)
    return [DEFAULT_COPPER_M] * len(names), [board_m / count] * (len(names) - 1), notes


def _pad_drill_mm(pad: Any) -> float:
    try:
        size = pad.GetDrillSize()
        return min(_mm(size.x), _mm(size.y))
    except Exception:
        return 0.0


def _is_pth(pad: Any) -> bool:
    try:
        return pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and _pad_drill_mm(pad) > 0
    except Exception:
        return False


def track_width_report(tracks: Sequence[Tuple[str, float]]) -> Dict[str, Dict[str, Any]]:
    """Per net, the track widths (mm, 4 decimals) and the number of tracks.

    ``tracks``: ``(net name, width mm)`` per track or arc segment.
    """
    out: Dict[str, Dict[str, Any]] = {}
    for net, width in tracks:
        entry = out.setdefault(net, {"widths": set(), "trackCount": 0})
        entry["widths"].add(round(float(width), 4))
        entry["trackCount"] += 1
    for entry in out.values():
        entry["widths"] = sorted(entry["widths"])
        entry["multipleWidths"] = len(entry["widths"]) > 1
    return out


class NetCopper:
    """One net's copper collected from the board."""

    def __init__(self, board: Any, net_name: str, copper_override_um: Dict[str, float]) -> None:
        from utils.copper_resistance import Barrel, CopperModelError

        self.notes: List[str] = []
        layers = copper_layers(board)
        names = [name for _, name in layers]
        self.layer_names = names
        thickness, gaps, notes = stackup_thicknesses(board, names)
        self.notes.extend(notes)
        user_to_canonical = {}
        for layer_id, name in layers:
            user = user_layer_name(board, layer_id)
            if user:
                user_to_canonical[user] = name
        for layer, um in (copper_override_um or {}).items():
            canonical = layer if layer in names else user_to_canonical.get(layer)
            if canonical is None:
                raise CopperModelError(
                    f"copperUm names {layer!r}, not a copper layer of this board"
                )
            thickness[names.index(canonical)] = float(um) * 1e-6
        self.thickness = thickness
        self.gaps = gaps
        index_of = {layer_id: k for k, (layer_id, _) in enumerate(layers)}

        shapes: Dict[str, List[Polygon]] = {name: [] for name in names}
        barrels: List[Any] = []
        for item in board.GetTracks():
            if str(item.GetNetname()) != net_name:
                continue
            if is_via(item):
                pos = item.GetPosition()
                top = index_of.get(int(item.TopLayer()), 0)
                bottom = index_of.get(int(item.BottomLayer()), len(names) - 1)
                top, bottom = min(top, bottom), max(top, bottom)
                for k in range(top, bottom + 1):
                    shapes[names[k]].extend(item_polygons(item, layers[k][0]))
                barrels.append(
                    Barrel(_mm(pos.x), _mm(pos.y), _mm(item.GetDrillValue()), top, bottom)
                )
                continue
            layer_id = int(item.GetLayer())
            if layer_id in index_of:
                shapes[names[index_of[layer_id]]].extend(item_polygons(item, layer_id))

        self.pads: Dict[str, List[Tuple[str, Polygon]]] = {}
        self.pad_centres: Dict[str, Tuple[float, float]] = {}
        for fp in board.GetFootprints():
            ref = str(fp.GetReference())
            for pad in fp.Pads():
                if str(pad.GetNetname()) != net_name:
                    continue
                key = f"{ref}.{pad.GetNumber()}"
                pos = pad.GetPosition()
                self.pad_centres.setdefault(key, (_mm(pos.x), _mm(pos.y)))
                parts = self.pads.setdefault(key, [])
                for layer_id, name in layers:
                    if not pad.IsOnLayer(layer_id):
                        continue
                    polys = item_polygons(pad, layer_id)
                    shapes[name].extend(polys)
                    parts.extend((name, p) for p in polys)
                if _is_pth(pad):
                    barrels.append(Barrel(_mm(pos.x), _mm(pos.y), _pad_drill_mm(pad)))

        for zone in board.Zones():
            if str(zone.GetNetname()) != net_name:
                continue
            if callable(getattr(zone, "GetIsRuleArea", None)) and zone.GetIsRuleArea():
                continue
            for layer_id, name in layers:
                if not zone.IsOnLayer(layer_id):
                    continue
                if not zone.HasFilledPolysForLayer(layer_id):
                    continue
                shapes[name].extend(polyset_polygons(zone.GetFilledPolysList(layer_id)))
        self.shapes = shapes
        self.barrels = barrels


class CopperResistanceCommands:
    """Read-only copper analysis. Holds the board the interface last loaded."""

    def __init__(self, board: Any = None) -> None:
        self.board = board

    # ------------------------------------------------------------------ #

    def analyze_copper_resistance(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self.board:
            return _failure("No board is loaded", "Load or create a board first")
        try:
            return self._analyze(params)
        except InvalidParameter as exc:
            return _failure("Invalid parameter", str(exc))
        except ImportError as exc:
            return _failure(
                "numpy and scipy are needed",
                f"{exc}. Install them into the Python that runs the server: "
                "pip install numpy scipy",
            )
        except ValueError as exc:  # CopperModelError: a model that cannot be built
            return _failure("Cannot solve the copper resistance", str(exc))
        except Exception as exc:
            logger.error(f"analyze_copper_resistance failed: {exc}")
            return _failure("Failed to analyze copper resistance", str(exc))

    def _analyze(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from utils.copper_resistance import CopperModel

        requested = params.get("net")
        if not isinstance(requested, str) or not requested:
            return _failure("Missing net", "net is required")
        pairs = params.get("pairs")
        if not isinstance(pairs, list) or not pairs:
            return _failure("Missing pairs", 'pairs is required: [["U1.3", "J1.1"], ...]')
        for k, pair in enumerate(pairs):
            if (
                not isinstance(pair, (list, tuple))
                or len(pair) != 2
                or not all(isinstance(p, str) and "." in p for p in pair)
            ):
                return _failure(
                    "Invalid pairs", f'pairs[{k}] must be two pads as "REF.PAD", got {pair!r}'
                )
        net = resolve_net_or_pad(board_net_names(self.board), requested, board_pad_nets(self.board))
        if net is None:
            return _failure(
                f"Net {requested} was not found",
                "No board net has that name, and it is not a pad (REF.PAD) on a net",
            )
        current = params.get("current")
        if current is not None:
            current = _number(current, "current (A)", 0.0, minimum=None)
            if current < 0:
                raise InvalidParameter(f"current must be 0 A or more, got {current:g}")
        cell = _number(params.get("cellMm"), "cellMm", DEFAULT_CELL_MM)
        plating = _number(params.get("platingUm"), "platingUm", PLATING_UM) * 1e-6
        temp_c = _number(params.get("tempC"), "tempC", REFERENCE_TEMP_C, minimum=-273.15)
        copper_um = _copper_override(params.get("copperUm"))

        copper = NetCopper(self.board, net, copper_um)
        model = CopperModel(
            copper.layer_names,
            copper.thickness,
            copper.gaps,
            copper.shapes,
            copper.barrels,
            cell_mm=cell,
            plating_m=plating,
        )

        results: List[Dict[str, Any]] = []
        warnings: List[str] = list(copper.notes)
        for a_key, b_key in pairs:
            entry: Dict[str, Any] = {"from": a_key, "to": b_key}
            missing = [k for k in (a_key, b_key) if k not in copper.pads]
            if missing:
                entry["error"] = f"not a pad of net {net}: {', '.join(missing)}"
                warnings.append(f"{a_key} -> {b_key}: {entry['error']}")
                results.append(entry)
                continue
            a = model.electrode(copper.pads[a_key], copper.pad_centres.get(a_key))
            b = model.electrode(copper.pads[b_key], copper.pad_centres.get(b_key))
            empty = [k for k, cells in ((a_key, a), (b_key, b)) if len(cells) == 0]
            if empty:
                entry["error"] = (
                    f"no copper cell under {', '.join(empty)} at {cell:g} mm; "
                    "use a smaller cellMm"
                )
                warnings.append(f"{a_key} -> {b_key}: {entry['error']}")
                results.append(entry)
                continue
            solved = model.resistance(a, b)
            entry["cells"] = solved["cells"]
            entry["layersUsed"] = solved["layersUsed"]
            if not solved["connected"] or math.isinf(solved["resistance"]):
                entry["connected"] = False
                entry["resistanceMilliohm"] = None
                warnings.append(f"{a_key} and {b_key} are not connected in copper on {net}")
            else:
                r = resistance_at(solved["resistance"], temp_c)
                entry["connected"] = True
                entry["resistanceMilliohm"] = round(r * 1e3, 4)
                if current is not None:
                    entry["currentA"] = current
                    entry["dropMv"] = round(r * current * 1e3, 3)
                    entry["lossMw"] = round(r * current * current * 1e3, 3)
            results.append(entry)

        result: Dict[str, Any] = {
            "success": True,
            "net": net,
            "netRequested": requested,
            "cellMm": cell,
            "tempC": temp_c,
            "copperCells": model.n,
            "layers": [
                {"name": n, "copperUm": round(t * 1e6, 2)}
                for n, t in zip(copper.layer_names, copper.thickness)
            ],
            "barrels": len(copper.barrels),
            "pairs": results,
            "basis": (
                "2-D finite-difference DC solve: copper at 1.72e-8 ohm m at 20 C, scaled "
                f"to {temp_c:g} C by 1 + 0.00393/K x (T - 20 C); {cell:g} mm cells, barrels "
                f"{plating * 1e6:g} um plating across the stack-up gaps. The copper "
                "temperature is the caller's: the solve adds no self-heating"
            ),
        }
        if warnings:
            result["warnings"] = warnings
        return result

    # ------------------------------------------------------------------ #

    def check_track_widths(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self.board:
            return _failure("No board is loaded", "Load or create a board first")
        try:
            wanted: Optional[set] = None
            warnings: List[str] = []
            if params.get("nets"):
                names = board_net_names(self.board)
                pad_nets = board_pad_nets(self.board)
                wanted = set()
                for n in params["nets"]:
                    resolved = resolve_net_or_pad(names, str(n), pad_nets)
                    if resolved is None:
                        warnings.append(f"no board net matches {n}")
                    else:
                        wanted.add(resolved)
            tracks = []
            for item in self.board.GetTracks():
                if is_via(item):
                    continue
                net = str(item.GetNetname())
                if wanted is not None and net not in wanted:
                    continue
                tracks.append((net, _mm(item.GetWidth())))
            report = track_width_report(tracks)
            nets = [{"net": n, **report[n]} for n in sorted(report)]
            flagged = [n["net"] for n in nets if n["multipleWidths"]]
            if params.get("onlyMultiple"):
                nets = [n for n in nets if n["multipleWidths"]]
            result: Dict[str, Any] = {
                "success": True,
                "message": f"{len(flagged)} nets with more than one track width",
                "multipleWidthNets": flagged,
                "nets": nets,
            }
            if warnings:
                result["warnings"] = warnings
            return result
        except Exception as exc:
            logger.error(f"check_track_widths failed: {exc}")
            return _failure("Failed to check track widths", str(exc))
