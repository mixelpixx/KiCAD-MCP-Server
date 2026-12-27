"""Per-net spanning tree estimates from pad centres, not editor connectivity."""

import math
from typing import Any, Dict, Iterable, List, Tuple


def live_airwires(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    pads = (
        (pad.net.name, fp.reference_field.text.value, pad.number, pad.position)
        for fp in board.get_footprints()
        for pad in fp.definition.pads
    )
    return estimate_airwires(pads, params)


def estimate_airwires(
    pads_in: Iterable[Tuple[str, str, str, Any]], params: Dict[str, Any]
) -> Dict[str, Any]:
    """Both backends supply absolute positions in nanometres."""
    nets_filter = params.get("nets")
    if nets_filter:
        nets_filter = set(nets_filter)
    max_pads_per_net = int(params.get("maxPadsPerNet", 128))
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for net, reference, number, pos in pads_in:
        if not net or (nets_filter is not None and net not in nets_filter):
            continue
        grouped.setdefault(net, []).append(
            {
                "reference": reference,
                "number": number,
                "position": {"x": pos.x / 1_000_000, "y": pos.y / 1_000_000, "unit": "mm"},
            }
        )

    nets = []
    total_length = 0.0
    total_segments = 0
    for net, pads in sorted(grouped.items()):
        if len(pads) > max_pads_per_net:
            nets.append(
                {
                    "net": net,
                    "padCount": len(pads),
                    "skipped": True,
                    "reason": f"pad count exceeds maxPadsPerNet={max_pads_per_net}",
                }
            )
            continue
        segments = _mst_airwires(pads)
        length = sum(seg["length_mm"] for seg in segments)
        total_length += length
        total_segments += len(segments)
        nets.append(
            {
                "net": net,
                "padCount": len(pads),
                "segmentCount": len(segments),
                "estimatedLengthMm": round(length, 3),
                "segments": segments,
            }
        )
    return {
        "success": True,
        "netCount": len(nets),
        "segmentCount": total_segments,
        "estimatedLengthMm": round(total_length, 3),
        "nets": nets,
    }


def _mst_airwires(pads: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if len(pads) < 2:
        return []
    remaining = set(range(1, len(pads)))
    connected = {0}
    segments = []
    while remaining:
        best = None
        for i in connected:
            pi = pads[i]["position"]
            for j in remaining:
                pj = pads[j]["position"]
                dx = pj["x"] - pi["x"]
                dy = pj["y"] - pi["y"]
                length = math.hypot(dx, dy)
                if best is None or length < best[0]:
                    best = (length, i, j, dx, dy)
        if best is None:
            break
        length, i, j, dx, dy = best
        remaining.remove(j)
        connected.add(j)
        segments.append(
            {
                "from": {"reference": pads[i]["reference"], "pad": pads[i]["number"]},
                "to": {"reference": pads[j]["reference"], "pad": pads[j]["number"]},
                "start": pads[i]["position"],
                "end": pads[j]["position"],
                "dx_mm": round(dx, 3),
                "dy_mm": round(dy, 3),
                "length_mm": round(length, 3),
                "angle_deg": round(math.degrees(math.atan2(dy, dx)), 2),
            }
        )
    return segments
