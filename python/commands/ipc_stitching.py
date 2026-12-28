"""Plan through vias from live copper, then apply one checked editor transaction."""

import hashlib
import json
import math
import time
from collections import Counter
from contextlib import contextmanager, suppress
from itertools import product
from pathlib import Path
from typing import Any, Dict

from utils.ipc_snapshot import board_snapshot

NM = 1_000_000
MAX_CANDIDATES = 250_000
MAX_BATCH = 10_000


@contextmanager
def stitching_client(shared):
    from kipy import KiCad

    source = shared._client
    client = KiCad(
        socket_path=source._socket_path, kicad_token=source._kicad_token, timeout_ms=60000
    )
    try:
        yield client
    finally:
        with suppress(Exception):
            client._client._conn.close()


def _nm(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= 2147.483647
    ):
        raise ValueError("Expected a finite non-negative dimension in mm")
    return round(value * NM)


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected a non-negative integer")
    return value


def _candidates(params, bounds, footprints, inset, spacing, strategies):
    left, top, right, bottom = bounds
    x0, y0 = left + inset, top + inset
    x1, y1 = right - inset, bottom - inset
    if x0 >= x1 or y0 >= y1:
        raise ValueError("Edge margin too large for this board")
    radius = _count(params.get("densifyRadius", 2))
    refs = params.get("densifyRefs", [])
    if not isinstance(refs, list) or not all(isinstance(r, str) and r for r in refs):
        raise ValueError("densifyRefs must contain reference designators")
    origins = []
    if "around_refs" in strategies:
        by_ref = {}
        for fp in footprints:
            by_ref.setdefault(fp.reference_field.text.value, []).append(fp.position)
        for ref in refs:
            matches = by_ref.get(ref, [])
            if len(matches) != 1:
                raise ValueError(f"Missing or ambiguous reference: {ref}")
            origins.append(matches[0])
    grid = "grid" in strategies or "in_zones" in strategies
    count = len(origins) * (2 * radius + 1) ** 2
    if grid:
        count += ((x1 - x0) // spacing + 1) * ((y1 - y0) // spacing + 1)
    if count > MAX_CANDIDATES:
        raise ValueError("Too many stitching candidates; increase spacing or reduce densifyRadius")

    def generate():
        for pos in origins:
            for i, j in product(range(-radius, radius + 1), repeat=2):
                yield pos.x + i * spacing, pos.y + j * spacing
        if grid:
            yield from product(range(x0, x1 + 1, spacing), range(y0, y1 + 1, spacing))

    return count, generate()


def _net(board, name):
    choices = [name] if name is not None else ["GND", "GROUND", "VSS", "/GND"]
    nets = board.get_nets()
    for key in choices:
        matches = [n for n in nets if key and n.name == key]
        if len(matches) == 1:
            return matches[0]
    raise ValueError("No matching ground net; specify gndNet")


def _plan(board, params, rules, deadline):
    from commands.stitch_geometry import obstacles
    from commands.stitch_outline import filled, outline
    from kipy.board_types import Via
    from kipy.geometry import Vector2

    if not hasattr(Via, "is_free"):
        raise ValueError("Live stitching requires free via support (kicad-python 0.9.3+)")
    strategies = params.get("strategies") or ["grid"]
    if not isinstance(strategies, list) or not set(strategies) <= {
        "grid",
        "around_refs",
        "in_zones",
    }:
        raise ValueError("Expected grid, around_refs or in_zones")
    size = _nm(params.get("viaSize", 0.6))
    drill = _nm(params.get("viaDrill", 0.3))
    spacing = _nm(params.get("spacing", 5.0))
    limit = params.get("maxVias")
    if limit is not None:
        _count(limit)
    if not spacing or not 0 < drill < size:
        raise ValueError("Use positive spacing and a drill smaller than the via")
    for label, value, key in (
        ("Via diameter", size, "min_via_diameter"),
        ("Drill", drill, "min_through_hole_diameter"),
        ("Annular width", (size - drill) / 2, "min_via_annular_width"),
    ):
        if value < _nm(rules[key]):
            raise ValueError(f"{label} {value / NM:g} mm below board minimum {rules[key]} mm")
    radius = (size + 1) // 2
    clearance = max(_nm(params.get("clearance", 0.2)), _nm(rules["min_clearance"]))
    inset = radius + max(
        _nm(params.get("edgeMargin", 0.5)), _nm(rules["min_copper_edge_clearance"])
    )
    hole_gap = _nm(rules["min_hole_to_hole"])
    separation = max(size + clearance, drill + hole_gap)
    net = _net(board, params.get("gndNet"))
    footprints = list(board.get_footprints())
    bounds, inside = outline(board, footprints, inset)
    count, points = _candidates(params, bounds, footprints, inset, spacing, strategies)
    contains = filled(board, net.name) if "in_zones" in strategies else None
    blocked = obstacles(
        board,
        footprints,
        net.name,
        radius,
        drill,
        clearance,
        hole_gap,
        _nm(rules["min_hole_clearance"]),
    )
    cells = {}
    vias = []
    zone_skips = collisions = 0
    for x, y in points:
        if limit is not None and len(vias) >= limit:
            break
        if time.monotonic() > deadline:
            raise TimeoutError("Stitching plan timed out; increase spacing or reduce maxVias")
        if contains is not None and not contains(x, y):
            zone_skips += 1
            continue
        i, j = x // separation, y // separation
        nearby = any(
            (x - a) ** 2 + (y - b) ** 2 < separation**2
            for u in range(i - 1, i + 2)
            for v in range(j - 1, j + 2)
            for a, b in cells.get((u, v), ())
        )
        if nearby or not inside(x, y) or blocked(x, y):
            collisions += 1
            continue
        if len(vias) >= MAX_BATCH:
            raise ValueError("More than 10000 vias; set maxVias or increase spacing")
        cells.setdefault((i, j), []).append((x, y))
        via = Via()
        via.position = Vector2.from_xy(x, y)
        via.diameter = size
        via.drill_diameter = drill
        via.net = net
        via.is_free = True
        if not via.is_free or not via.proto.is_free:
            raise ValueError("This IPC version cannot create free vias")
        vias.append(via)
    return vias, dict(
        gnd_net=net.name,
        candidates_evaluated=count,
        skipped_by_zone_membership=zone_skips,
        skipped_by_collision=collisions,
        strategies=strategies,
        dry_run=params.get("dryRun", False),
        via_size_mm=size / NM,
        via_drill_mm=drill / NM,
        clearance_mm=clearance / NM,
        spacing_mm=spacing / NM,
        drc_rejected=[],
    )


def _geometry(v):
    drill = v.padstack.drill
    return (
        v.position.x,
        v.position.y,
        v.net.name,
        v.diameter,
        v.drill_diameter,
        v.type,
        drill.start_layer,
        drill.end_layer,
        v.is_free,
    )


def _apply(board, vias, check_target):
    expected = Counter(map(_geometry, vias))
    existing = {v.id.value for v in board.get_vias()}
    check_target()
    commit = board.begin_commit()
    try:
        created = list(board.create_items(vias))
        ids = {v.id.value for v in created}
        if (
            ids & existing
            or not all(ids)
            or len(ids) != len(vias)
            or Counter(map(_geometry, created)) != expected
        ):
            raise RuntimeError("KiCad returned incomplete or altered stitching vias")
        requested = {v.id.value: _geometry(v) for v in created}
    except Exception as exc:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            return {
                "success": False,
                "committed": None,
                "message": "Rollback unconfirmed. Inspect KiCad before retrying. "
                "Run refill_zones before saving or exporting.",
                "errorDetails": f"{exc}; {rollback}",
            }
        return {
            "success": False,
            "committed": False,
            "message": "Stitching cancelled",
            "errorDetails": str(exc),
        }
    push_error = None
    try:
        board.push_commit(commit, "Add ground stitching vias")
    except Exception as exc:
        push_error = str(exc)
    try:
        check_target()
        actual = {v.id.value: _geometry(v) for v in board.get_vias() if v.id.value in ids}
        if push_error is not None and not actual:
            board.drop_commit(commit)
            return {
                "success": False,
                "committed": False,
                "message": "Stitching cancelled; no new vias found.",
                "errorDetails": push_error,
            }
        if actual != requested:
            raise RuntimeError("Missing or altered vias after commit")
    except Exception as exc:
        return {
            "success": False,
            "committed": True if push_error is None else None,
            "message": "Could not verify stitching. Inspect KiCad before retrying. "
            "Run refill_zones before saving or exporting.",
            "errorDetails": str(exc) if push_error is None else f"EndCommit: {push_error}; {exc}",
        }
    return None


def _snapshot(path, board, with_drc):
    settings = path.with_suffix(".kicad_pro").read_bytes()
    custom = None
    if with_drc:
        project = board.document.project
        src = Path(project.path) / (project.name + ".kicad_dru")
        try:
            custom = src.read_bytes()
        except FileNotFoundError:
            pass
        if custom is not None:
            path.with_suffix(".kicad_dru").write_bytes(custom)
    return (hashlib.sha256(path.read_bytes()).digest(), settings, custom)


def stitch(board: Any, params: Dict[str, Any], check_target) -> Dict[str, Any]:
    dry = params.get("dryRun", False)
    drc = params.get("verifyWithDrc", False)
    if not isinstance(dry, bool) or not isinstance(drc, bool):
        raise ValueError("dryRun and verifyWithDrc must be boolean")
    check_target()
    with board_snapshot(board) as path:
        before = _snapshot(path, board, drc and not dry)
        rules = json.loads(before[1])["board"]["design_settings"]["rules"]
        vias, summary = _plan(board, params, rules, time.monotonic() + 90)
        if drc and not dry:
            from commands.stitch_drc import verify

            summary["drc_runs"] = 0
            if vias:
                vias, summary["drc_rejected"], summary["drc_runs"] = verify(path, vias)
    check_target()
    if vias and not dry:
        with board_snapshot(board) as path:
            if _snapshot(path, board, drc) != before:
                raise RuntimeError("Board or rules changed during stitching. Preview again.")
        failure = _apply(board, vias, check_target)
        if failure:
            return failure
    summary["placed_count"] = len(vias)
    committed = bool(vias) and not dry
    return {
        "success": True,
        "committed": committed,
        "message": (
            "Run refill_zones before saving or exporting. Use save_project to persist the vias."
            if committed
            else "No changes made."
        ),
        "summary": summary,
        "placed": [dict(x=v.position.x / NM, y=v.position.y / NM, unit="mm") for v in vias],
    }
