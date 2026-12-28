"""Edit one class in the open project without writing behind KiCad."""

import math
from copy import deepcopy
from typing import Any, Dict

_FIELDS = {
    "trackWidth": "track_width",
    "clearance": "clearance",
    "viaDiameter": "via_diameter",
    "viaDrill": "via_drill",
    "diffPairWidth": "diff_pair_track_width",
    "diffPairGap": "diff_pair_gap",
}


def _nm(key, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number in mm")
    if not 0 <= value <= 2147.483647 or not math.isfinite(value):
        raise ValueError(f"{key} is outside KiCad's nanometre range")
    nm = round(value * 1_000_000)
    if nm == 0 and (value != 0 or key != "clearance"):
        raise ValueError(f"{key} must be at least one nanometre")
    return nm


def _prepare(classes, params):
    from kipy.project import project_settings_pb2

    name = params.get("name")
    if (
        not isinstance(name, str)
        or not name
        or name.strip() != name
        or any(c in name for c in ",\n\r\0")
    ):
        raise ValueError("Provide a non-empty, unambiguous net class name")
    if params.get("nets", []) != []:
        raise ValueError("IPC cannot assign nets. Omit nets or use file mode after closing KiCad.")
    if any(params.get(k) is not None for k in ("uviaDiameter", "uviaDrill")):
        raise ValueError("KiCad IPC does not retain microvia rules. Use file mode instead.")
    matches = [c for c in classes if c.name.casefold() == name.casefold()]
    if len(matches) > 1 or (matches and matches[0].name != name):
        raise ValueError("Ambiguous net class name; use the exact spelling")
    template = matches[0] if matches else next((c for c in classes if c.name == "Default"), None)
    if template is None or template.type != project_settings_pb2.NetClassType.NCT_EXPLICIT:
        raise ValueError("Expected an explicit net class or a Default template")
    item = deepcopy(template)
    if not matches:
        item.proto.name = name
        item.proto.ClearField("constituents")
        item.priority = 0
    values = dict(params)
    if "traceWidth" in params:
        values["trackWidth"] = params["traceWidth"]
    for key, field in _FIELDS.items():
        if values.get(key) is None:
            continue
        nm = _nm(key, values[key])
        if field == "via_diameter" and not item.proto.board.via_stack.copper_layers:
            item.proto.board.via_stack.copper_layers.add()
        setattr(item, field, nm)
    if (
        item.via_diameter is not None
        and item.via_drill is not None
        and item.via_drill >= item.via_diameter
    ):
        raise ValueError("Via drill must be smaller than via diameter")
    return item


def create_live_netclass(board: Any, params: Dict[str, Any], check_target) -> Dict[str, Any]:
    project = board.get_project()
    if not hasattr(project, "set_net_classes"):
        raise ValueError("Live net class editing requires kicad-python 0.9+ and KiCad 11")
    item = _prepare(project.get_net_classes(), params)
    check_target()
    # SetNetClasses is project-scoped. Merge only this class; never replace the map.
    try:
        project.set_net_classes([item])
        check_target()
        actual = next((c for c in project.get_net_classes() if c.name == item.name), None)
        if actual is None or any(getattr(actual, f) != getattr(item, f) for f in _FIELDS.values()):
            raise RuntimeError("KiCad did not return the expected class and rules")
    except Exception as exc:
        return {
            "success": False,
            "message": "Could not verify the net class update. Inspect Board Setup before retrying.",
            "errorDetails": str(exc),
            "persisted": False,
        }
    rules = {}
    for key, field in _FIELDS.items():
        value = getattr(actual, field)
        rules[key] = value / 1_000_000 if value is not None else None
    return {
        "success": True,
        "message": f"Updated {item.name} in KiCad. Not saved yet; use save_project to persist it.",
        "netClass": {"name": item.name, "nets": [], **rules},
        "persisted": False,
    }
