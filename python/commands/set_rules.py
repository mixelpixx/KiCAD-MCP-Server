"""Design limits belong to the project; routing sizes belong to Default."""

import json
from pathlib import Path

from utils.project_settings_guard import require_unlocked_files, write_project_json_atomic

from utils import ipc_design_rules

_SIZES = {"trackWidth": "track_width", "viaDiameter": "via_diameter", "viaDrill": "via_drill"}
_LIMITS = {
    key: ipc_design_rules._LIMITS[key]
    for key in (
        "clearance",
        "minTrackWidth",
        "minViaDiameter",
        "microViaDiameter",
        "microViaDrill",
        "minMicroViaDiameter",
        "minMicroViaDrill",
        "holeClearance",
        "holeToHoleMin",
    )
}
_LIMITS.update(
    minHoleDiameter="min_through_hole_diameter",
    minViaDrill="min_through_hole_diameter",
    minThroughDrill="min_through_hole_diameter",
)


def _updates(params):
    sizes = {}
    limits = {}
    for key, value in params.items():
        if key in ("boardPath", "pcbPath"):
            continue
        if key not in _SIZES and key not in _LIMITS:
            raise ValueError(f"Unsupported design rule: {key}")
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not 0 <= value <= 2147.483647
        ):
            raise ValueError(f"{key} must be a non-negative number in mm within KiCad's range")
        nm = round(value * 1000000)
        if nm == 0 and (value != 0 or key in _SIZES):
            raise ValueError(f"{key} must be at least one nanometre")
        mm = nm / 1000000
        if key in _SIZES:
            sizes[key] = mm
        else:
            field = _LIMITS[key]
            if field in limits and limits[field] != mm:
                raise ValueError(f"Conflicting values for {field}")
            limits[field] = mm
    if not sizes and not limits:
        raise ValueError("Provide at least one design rule")
    return sizes, limits


def _pair(values, diameter, drill):
    if (
        diameter in values
        and drill in values
        and values[diameter]
        and values[drill] >= values[diameter]
    ):
        raise ValueError(f"{drill} must be smaller than {diameter}")


def update_live(board, params, check_target):
    from commands.ipc_netclass import create_live_netclass

    sizes, limits = _updates(params)
    if limits:
        raise ValueError(
            "IPC cannot set global limits. Close the target project and supply boardPath. No defaults changed."
        )
    check_target()
    current = ipc_design_rules.live_design_rules(board)["rules"]
    expected = {**current, **sizes}
    _pair(expected, "viaDiameter", "viaDrill")
    result = create_live_netclass(board, {"name": "Default", **sizes}, check_target)
    if not result["success"]:
        return result
    try:
        observed = ipc_design_rules.live_design_rules(board)
        check_target()
        if observed["rules"] != expected:
            raise ValueError("Unexpected project rules after updating Default")
    except Exception as exc:
        return dict(
            success=False,
            persisted=False,
            message="Cannot verify the live defaults. Inspect Board Setup before retrying.",
            errorDetails=str(exc),
        )
    return dict(
        **observed,
        persisted=False,
        message="Updated Default routing sizes in KiCad. Use save_project to persist the change.",
    )


def update_saved(path: Path, params, check_target):
    sizes, limits = _updates(params)
    project = path.with_suffix(".kicad_pro")

    def guard():
        check_target()
        if (
            path.suffix != ".kicad_pcb"
            or not path.is_file()
            or path.is_symlink()
            or project.is_symlink()
            or not project.is_file()
        ):
            raise ValueError("Expected an existing PCB and matching project, not symlinks")
        require_unlocked_files(path, project, path.with_suffix(".kicad_sch"))

    guard()
    before = project.read_bytes()
    data = json.loads(before)
    settings = data["board"].setdefault("design_settings", {})
    rules = settings.setdefault("rules", {})
    defaults = [c for c in data["net_settings"]["classes"] if c["name"] == "Default"]
    if len(defaults) != 1:
        raise ValueError("Expected one Default net class")
    default = defaults[0]
    rules.update(limits)
    for key, mm in sizes.items():
        default[_SIZES[key]] = mm
    _pair(default, "via_diameter", "via_drill")
    _pair(rules, "min_microvia_diameter", "min_microvia_drill")

    def revalidate():
        guard()
        if project.read_bytes() != before:
            raise ValueError("Project changed while editing design rules")

    write_project_json_atomic(str(project), data, before_replace=revalidate)
    values = {k: rules[v] for k, v in ipc_design_rules._LIMITS.items() if v in rules}
    values.update({k: default[v] for k, v in _SIZES.items() if v in default})
    return dict(
        success=True,
        persisted=True,
        projectFile=str(project),
        rules=values,
        routingSizesSource="Default netclass",
        message="Updated saved project rules",
        _backend="file",
        _realtime=False,
    )
