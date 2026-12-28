"""Translate live copper in a single KiCad editor transaction."""

import math
from collections import Counter, defaultdict

from commands.routing_preflight import preflight


def _target_nets(found, sources, targets, offset):
    """Only translate matching pad layouts. Never guess a target by net name."""
    dx, dy = offset
    mapping = {}
    reverse = {}
    for src, dst in zip(sources, targets):
        a, b = found[src], found[dst]
        if (b.position.x - a.position.x, b.position.y - a.position.y) != offset:
            raise ValueError(f"{src} and {dst} do not share the group translation")
        if a.layer != b.layer:
            raise ValueError(f"{src} and {dst} are on different sides")
        pads = defaultdict(list)
        for pad in b.definition.pads:
            pads[pad.number].append(pad)
        for pad in a.definition.pads:
            if not pad.net.name:
                continue
            candidates = [
                p
                for p in pads[pad.number]
                if abs(p.position.x - pad.position.x - dx) <= 2
                and abs(p.position.y - pad.position.y - dy) <= 2
                and set(p.padstack.layers) == set(pad.padstack.layers)
            ]
            if not pad.number or len(candidates) != 1 or not candidates[0].net.name:
                raise ValueError(
                    f"No unique matching connected pad for {src}.{pad.number} on {dst}"
                )
            net = candidates[0].net
            if mapping.setdefault(pad.net.name, net).name != net.name:
                raise ValueError(f"Source net {pad.net.name} maps to multiple target nets")
            if reverse.setdefault(net.name, pad.net.name) != pad.net.name:
                raise ValueError(f"Multiple source nets would merge into {net.name}")
    return mapping


def _selection(board, sources, targets, allow_shared):
    if not all(
        isinstance(group, list) and group and all(isinstance(s, str) and s for s in group)
        for group in (sources, targets)
    ):
        raise ValueError("Provide non-empty sourceRefs and targetRefs arrays")
    if len(sources) != len(targets):
        raise ValueError("Mismatched component counts")
    if any(len(group) != len(set(group)) for group in (sources, targets)):
        raise ValueError("Duplicate component references")
    required = set(sources + targets)
    found = {}
    footprints = list(board.get_footprints())
    for fp in footprints:
        ref = fp.reference_field.text.value
        if ref not in required:
            continue
        if ref in found:
            raise ValueError(f"Ambiguous component: {ref}")
        found[ref] = fp
    if required - found.keys():
        raise ValueError("Missing components: " + ", ".join(sorted(required - found.keys())))
    start = found[sources[0]].position
    end = found[targets[0]].position
    offset = (end.x - start.x, end.y - start.y)
    if offset == (0, 0):
        raise ValueError("Zero offset would duplicate copper in place")
    nets = _target_nets(found, sources, targets, offset)
    if not nets:
        raise ValueError("No source pad nets; live IPC will not copy unrelated nearby copper")
    shared = {
        pad.net.name
        for fp in footprints
        if fp.reference_field.text.value not in sources
        for pad in fp.definition.pads
        if pad.net.name in nets
    }
    if shared and allow_shared is not True:
        raise ValueError(
            "Nets extend outside sourceRefs: "
            + ", ".join(sorted(shared))
            + ". Include the whole group or set allowSharedNets=true to copy entire nets."
        )
    return offset, nets, sorted(shared)


def _geometry(item):
    from kipy.board_types import ArcTrack, Via

    if isinstance(item, Via):
        drill = item.padstack.drill
        return (
            "via",
            item.position.x,
            item.position.y,
            item.type,
            item.diameter,
            item.drill_diameter,
            drill.start_layer,
            drill.end_layer,
            item.net.name,
        )
    mid = (item.mid.x, item.mid.y) if isinstance(item, ArcTrack) else ()
    return (
        "track",
        item.start.x,
        item.start.y,
        mid,
        item.end.x,
        item.end.y,
        item.layer,
        item.width,
        item.net.name,
    )


def _copper_key(item):
    # Ignore direction only for duplicate detection, not commit verification.
    geometry = _geometry(item)
    if geometry[0] == "via":
        return geometry
    kind, x1, y1, mid, x2, y2, layer, width, net = geometry
    ends = tuple(sorted(((x1, y1), (x2, y2))))
    return kind, ends, mid, layer, width, net


def _create(board, copies, existing):
    expected = Counter(map(_geometry, copies))
    commit = board.begin_commit()
    try:
        result = board.create_items(copies)
        ids = {item.id.value for item in result}
        if not all(ids) or len(ids) != len(copies) or ids & existing:
            raise RuntimeError("KiCad did not return fresh IDs for all copies")
        if Counter(map(_geometry, result)) != expected:
            raise RuntimeError("KiCad returned unexpected routing geometry or nets")
        requested = {item.id.value: item.net.name for item in result}
    except Exception as exc:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            raise RuntimeError(f"{exc}; rollback unconfirmed: {rollback}") from exc
        raise

    # EndCommit can succeed even when its reply is lost. A rollback here
    # would target a potentially closed commit. Reconcile the IDs instead.
    try:
        board.push_commit(commit, "Copy routing pattern")
    except Exception as exc:
        return requested, commit, str(exc)
    return requested, commit, None


def copy_live(board, params):
    from kipy.board_types import ArcTrack
    from kipy.geometry import Vector2

    try:
        sources, targets = params.get("sourceRefs"), params.get("targetRefs")
        (dx, dy), mapping, shared = _selection(
            board, sources, targets, params.get("allowSharedNets")
        )
        width = params.get("traceWidth")
        if width is not None:
            if (
                isinstance(width, bool)
                or not math.isfinite(width)
                or not 1 <= width * 1e6 <= 2147483647
            ):
                raise ValueError("traceWidth must be a positive width in mm")
            width = int(width * 1_000_000)

        def translated(point):
            x, y = point.x + dx, point.y + dy
            if max(abs(x), abs(y)) > 2147483647:
                raise ValueError("Translated routing exceeds the KiCad coordinate range")
            return Vector2.from_xy(x, y)

        def clone(item):
            new = item.clone()
            new.net = mapping[item.net.name]
            new.proto.ClearField("parent")
            new.locked = False
            return new

        tracks = board.get_tracks()
        vias = board.get_vias() if params.get("includeVias", True) else []
        existing = {_copper_key(item) for item in [*tracks, *vias]}
        skipped = 0
        copies = []

        def add_if_missing(item):
            nonlocal skipped
            key = _copper_key(item)
            if key in existing:
                skipped += 1
            else:
                copies.append(item)

        for track in tracks:
            if track.net.name not in mapping:
                continue
            new = clone(track)
            new.start = translated(track.start)
            new.end = translated(track.end)
            if isinstance(track, ArcTrack):
                new.mid = translated(track.mid)
            if width is not None:
                new.width = width
            add_if_missing(new)
        ntracks = len(copies)
        for via in vias:
            if via.net.name in mapping:
                new = clone(via)
                new.position = translated(via.position)
                add_if_missing(new)
        nvias = len(copies) - ntracks
        warnings = []
        if skipped:
            warnings.append(f"Skipped {skipped} matching routing items already on the target nets.")
        net_counts = {}
        drc = None
        if copies:
            drc = preflight(board, copies, _geometry)
            warnings.extend(drc.get("warnings", []))
            if drc["newErrors"] or not drc["routingVerified"]:
                return {
                    "success": False,
                    "message": "Routing failed DRC or trial geometry/net checks; no copper added",
                    "drc": drc,
                    "warnings": warnings,
                    "netMapping": {name: net.name for name, net in mapping.items()},
                    "createdTraces": 0,
                    "createdVias": 0,
                }
            requested, commit, push_error = _create(
                board, copies, {item.id.value for item in [*tracks, *vias]}
            )
            warnings.append("DRC checked a temporary copy. Inspect the live result before saving.")
            if shared:
                warnings.append("Copied entire shared nets: " + ", ".join(shared))
            # Connectivity can assign nets at commit time. Never retry a committed
            # edit merely because the subsequent live read failed.
            try:
                live = list(board.get_tracks())
                if nvias:
                    live.extend(board.get_vias())
                nets = {item.id.value: item.net.name for item in live if item.id.value in requested}
                if push_error is not None and not nets:
                    # No IDs visible: EndCommit may never have reached KiCad.
                    # Release only this transaction so the next edit can begin.
                    board.drop_commit(commit)
                    return {
                        "success": False,
                        "committed": False,
                        "message": "Routing commit failed; none of the new items were found.",
                        "errorDetails": push_error,
                        "drc": drc,
                        "warnings": warnings,
                    }
                if nets.keys() != requested.keys():
                    raise RuntimeError("Not all created items were returned")
                if push_error is not None:
                    warnings.append("Commit reply lost; all new routing IDs found on the board.")
                net_counts = dict(Counter(nets.values()))
                if nets != requested:
                    return {
                        "success": False,
                        "committed": True,
                        "message": "KiCad reassigned copper after commit. Undo in KiCad; do not retry.",
                        "warnings": warnings,
                        "resultingNetCounts": net_counts,
                        "drc": drc,
                    }
            except Exception as exc:
                if push_error is not None:
                    return {
                        "success": False,
                        "committed": None,
                        "message": "Commit state unknown. Inspect the board in KiCad before retrying.",
                        "errorDetails": f"EndCommit: {push_error}; verification or cleanup: {exc}",
                        "drc": drc,
                        "warnings": warnings,
                    }
                net_counts = None
                warnings.append(f"Routing committed; unable to verify resulting nets: {exc}")
        return {
            "success": True,
            "message": f"Copied routing pattern: {ntracks} traces, {nvias} vias",
            "filterMethod": "net-based",
            "offset": {"x": dx / 1e6, "y": dy / 1e6, "unit": "mm"},
            "committed": bool(copies),
            "skippedExisting": skipped,
            "createdTraces": ntracks,
            "createdVias": nvias,
            "sourceComponents": sources,
            "targetComponents": targets,
            "resultingNetCounts": net_counts,
            "drc": drc,
            "netMapping": {name: net.name for name, net in mapping.items()},
            "warnings": warnings,
        }
    except Exception as exc:
        return {
            "success": False,
            "message": "Failed to copy routing pattern",
            "errorDetails": str(exc),
        }
