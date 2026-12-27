"""Shared bounding-box precheck, not a copper-rule DRC."""

from typing import Any, Dict, List, Optional


def placement_clearance(geometries: List[Dict[str, Any]], params: Dict[str, Any]) -> Dict[str, Any]:
    margin = float(params.get("margin", 0.0))
    pad_clearance = float(params.get("padClearance", params.get("pad_clearance", 0.0)))
    violations = []
    checks = [
        ("body_overlap", "body_bbox", "body_bbox", margin),
        ("courtyard_overlap", "courtyard_bbox", "courtyard_bbox", margin),
        ("keepout_violation", "keepout_bbox", "body_bbox", margin),
        ("silk_overlap", "silk_bbox", "silk_bbox", margin),
        ("text_overlap", "text_bbox", "text_bbox", margin),
        ("pad_clearance", "pads_bbox", "pads_bbox", pad_clearance),
    ]
    for i in range(len(geometries)):
        for j in range(i + 1, len(geometries)):
            a = geometries[i]
            b = geometries[j]
            for vtype, a_key, b_key, clearance in checks:
                for left, right in ((a, b), (b, a)) if a_key != b_key else ((a, b),):
                    abox = left.get(a_key)
                    bbox = right.get(b_key)
                    overlap = _bbox_overlap(abox, bbox, clearance)
                    if overlap:
                        violations.append(
                            {
                                "type": vtype,
                                "a": left["reference"],
                                "b": right["reference"],
                                "bbox": overlap,
                            }
                        )
    summary: Dict[str, int] = {}
    for violation in violations:
        summary[violation["type"]] = summary.get(violation["type"], 0) + 1
    return {
        "success": True,
        "clear": len(violations) == 0,
        "violationCount": len(violations),
        "summary": summary,
        "violations": violations,
    }


def _bbox_overlap(
    a: Optional[Dict[str, Any]], b: Optional[Dict[str, Any]], margin: float = 0.0
) -> Optional[Dict[str, Any]]:
    if not a or not b:
        return None
    ax1 = a["min_x"] - margin
    ay1 = a["min_y"] - margin
    ax2 = a["max_x"] + margin
    ay2 = a["max_y"] + margin
    bx1 = b["min_x"] - margin
    by1 = b["min_y"] - margin
    bx2 = b["max_x"] + margin
    by2 = b["max_y"] + margin
    if ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1:
        x1 = max(ax1, bx1)
        y1 = max(ay1, by1)
        x2 = min(ax2, bx2)
        y2 = min(ay2, by2)
        return {
            "min_x": round(x1, 3),
            "min_y": round(y1, 3),
            "max_x": round(x2, 3),
            "max_y": round(y2, 3),
            "width": round(x2 - x1, 3),
            "height": round(y2 - y1, 3),
            "unit": "mm",
        }
    return None
