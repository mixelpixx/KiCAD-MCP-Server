"""Read design limits in mm from a temporary IPC project snapshot."""

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict

_LIMITS = {
    "clearance": "min_clearance",
    "minTrackWidth": "min_track_width",
    "minViaDiameter": "min_via_diameter",
    "viasMinAnnularWidth": "min_via_annular_width",
    "microViaDiameter": "min_microvia_diameter",
    "microViaDrill": "min_microvia_drill",
    "minMicroViaDiameter": "min_microvia_diameter",
    "minMicroViaDrill": "min_microvia_drill",
    "minThroughDrill": "min_through_hole_diameter",
    "holeClearance": "min_hole_clearance",
    "holeToHoleMin": "min_hole_to_hole",
    "copperEdgeClearance": "min_copper_edge_clearance",
    "silkClearance": "min_silk_clearance",
}


def _mm(settings: Dict[str, Any], key: str) -> float:
    value = settings.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Missing or invalid project setting: {key}")
    return float(value)


def live_design_rules(board: Any) -> Dict[str, Any]:
    # SaveCopyOfDocument serializes the open project without saving the original.
    with TemporaryDirectory(prefix="kicad-rules-") as folder:
        copy = Path(folder) / "snapshot.kicad_pcb"
        board.save_as(str(copy), include_project=True)
        project_path = copy.with_suffix(".kicad_pro")
        if not project_path.is_file():
            raise ValueError("KiCad did not include project settings in the snapshot")
        project = json.loads(project_path.read_text(encoding="utf-8-sig"))

    limits = project["board"]["design_settings"]["rules"]
    rules = {name: _mm(limits, key) for name, key in _LIMITS.items()}
    # The router's transient toolbar selections are not exposed by kipy.
    defaults = [c for c in project["net_settings"]["classes"] if c.get("name") == "Default"]
    if len(defaults) != 1:
        raise ValueError("Expected one Default netclass in the project snapshot")
    rules.update(
        trackWidth=_mm(defaults[0], "track_width"),
        viaDiameter=_mm(defaults[0], "via_diameter"),
        viaDrill=_mm(defaults[0], "via_drill"),
    )
    return {"success": True, "rules": rules, "routingSizesSource": "Default netclass"}
