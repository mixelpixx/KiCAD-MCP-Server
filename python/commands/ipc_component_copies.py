"""Create independent copies of live footprints or KiCad 11 library items."""

import math
import re


def normalize_copy_params(params, *, array):
    """Normalize the MCP and standalone JSON-RPC names without mutating callers."""
    params = dict(params)
    pairs = (
        [("componentId", "footprint"), ("spacingX", "columnSpacing"), ("spacingY", "rowSpacing")]
        if array
        else [("reference", "sourceReference")]
    )
    for key, alias in pairs:
        if alias in params:
            if key in params and params[key] != params[alias]:
                raise ValueError(f"Conflicting {key} and {alias}")
            params[key] = params[alias]
    if array:
        if not params.get("componentId"):
            raise ValueError("componentId or footprint is required")
        grid = params.get("pattern", "grid") == "grid"
        if grid:
            total = _count(_count(params.get("rows")) * _count(params.get("columns")))
            if _count(params.get("count", total)) != total:
                raise ValueError("rows * columns must equal count")
            params["count"] = total
        else:
            _count(params.get("count"))
        point = "startPosition" if grid else "center"
        if "startX" in params or "startY" in params:
            if point in params or not {"startX", "startY"} <= params.keys():
                raise ValueError("Specify one complete array origin")
            params[point] = {"x": params["startX"], "y": params["startY"], "unit": "mm"}
        if "startReference" in params and ("referencePrefix" in params or "startNumber" in params):
            raise ValueError("Use startReference or referencePrefix/startNumber, not both")
        if "startNumber" in params:
            params["startReference"] = (
                f"{params.get('referencePrefix', 'U')}{params['startNumber']}"
            )
        if not grid and "angleStep" not in params:
            params["angleStep"] = 360 / _count(params.get("count"))
    else:
        _count(params.get("count", 1))
        if "offsetX" in params or "offsetY" in params:
            if "offset" in params:
                raise ValueError("Specify offset or offsetX/offsetY, not both")
            params["offset"] = {"x": params.get("offsetX", 0), "y": params.get("offsetY", 0)}
        if "position" in params and ("offset" in params or params.get("count", 1) != 1):
            raise ValueError("Absolute position requires one copy and no offset")
    return params


def _count(value):
    if type(value) is not int or not 1 <= value <= 1000:
        raise ValueError("Expected an integer count from 1 to 1000")
    return value


def _scale(point):
    return {"mm": 1000000, "mil": 25400, "inch": 25400000}[point.get("unit", "mm")]


def _duplicates(source, params, used):
    count = _count(params.get("count", 1))
    prefix = re.match(r"[^\d]*", source.reference_field.text.value).group() or "U"
    offset = params.get("offset") or {
        "x": params.get("offsetX", 0 if "offsetY" in params else 5),
        "y": params.get("offsetY", 0),
    }
    dx, dy = (int(offset.get(k, 0) * _scale(offset)) for k in ("x", "y"))
    position = params.get("position")
    if position and count != 1:
        raise ValueError("Absolute position requires count=1")
    n = 1
    for i in range(count):
        ref = params.get("newReference") if i == 0 else None
        if not ref:
            while f"{prefix}{n}" in used:
                n += 1
            ref = f"{prefix}{n}"
            n += 1
        if position:
            x, y = (int(position[k] * _scale(position)) for k in ("x", "y"))
        else:
            x, y = source.position.x + dx * (i + 1), source.position.y + dy * (i + 1)
        yield ref, x, y, params.get("rotation", source.orientation.degrees)


def _array(params):
    pattern = params.get("pattern", "grid")
    prefix = params.get("referencePrefix", "U")
    start = params.get("startNumber", 1)
    if params.get("startReference"):
        match = re.fullmatch(r"(.*?)(\d*)", params["startReference"])
        prefix, start = match[1] or "U", int(match[2] or 1)
    if pattern == "grid":
        rows, cols = _count(params["rows"]), _count(params["columns"])
        count = _count(rows * cols)
        if _count(params.get("count", count)) != count:
            raise ValueError("rows * columns must equal count")
        sx = params.get("spacingX", params.get("columnSpacing"))
        sy = params.get("spacingY", params.get("rowSpacing"))
        if not sx or not sy:
            raise ValueError("Nonzero row and column spacing required")
    elif pattern == "circular":
        count = _count(params["count"])
        step = params.get("angleStep", 360 / count)
        if not step or params["radius"] <= 0:
            raise ValueError("Invalid angleStep or radius")
    else:
        raise ValueError("Expected a grid or circular pattern")
    point = params.get("startPosition" if pattern == "grid" else "center")
    if not point:
        point = {"x": params["startX"], "y": params["startY"]}
    scale = _scale(point)
    for i in range(count):
        if pattern == "grid":
            x = point["x"] + (i % cols) * sx
            y = point["y"] + (i // cols) * sy
            angle = params.get("rotation", 0)
        else:
            a = params.get("angleStart", 0) + i * step
            x = point["x"] + params["radius"] * math.cos(math.radians(a))
            y = point["y"] + params["radius"] * math.sin(math.radians(a))
            angle = a + params.get("rotationOffset", 0)
        yield f"{prefix}{start + i}", int(x * scale), int(y * scale), angle


def verify_footprint(actual, expected, used_ids):
    from kicad_api.ipc_backend import _same_angle

    for item in [actual, *actual.definition.pads]:
        key = item.id.value
        if not key or key in used_ids:
            raise RuntimeError("KiCad returned a missing or reused footprint/pad UUID")
        used_ids.add(key)
    if (
        actual.proto.symbol_path.path
        or actual.reference_field.text.value != expected.reference_field.text.value
        or actual.value_field.text.value != expected.value_field.text.value
        or str(actual.definition.id) != str(expected.definition.id)
        or actual.layer != expected.layer
        or actual.position.x != expected.position.x
        or actual.position.y != expected.position.y
        or not _same_angle(actual.orientation.degrees, expected.orientation.degrees)
        or len(actual.definition.models) != len(expected.definition.models)
        or not _pads_match(actual, expected)
    ):
        raise RuntimeError("Created footprint does not match requested geometry or nets")


def _create(board, copies, used_ids):
    commit = board.begin_commit()
    try:
        created = {fp.reference_field.text.value: fp for fp in board.create_items(copies)}
        if len(created) != len(copies):
            raise RuntimeError("Incomplete footprint creation")
        ordered = []
        for expected in copies:
            actual = created[expected.reference_field.text.value]
            verify_footprint(actual, expected, used_ids)
            ordered.append(actual)
        board.push_commit(commit, f"Created {len(ordered)} components")
        return ordered
    except Exception as exc:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            raise RuntimeError(f"{exc}; rollback unconfirmed: {rollback}") from exc
        raise


def _pads_match(actual, expected):
    # KiCad converts board coordinates to local coordinates and back. A rotation
    # can round each axis by a nanometre; pad layers and nets must match exactly.
    def pads(fp):
        return sorted(
            (p.number, p.net.name, sorted(p.padstack.layers), p.position.x, p.position.y)
            for p in fp.definition.pads
        )

    got, wanted = pads(actual), pads(expected)
    return len(got) == len(wanted) and all(
        a[:3] == b[:3] and abs(a[3] - b[3]) <= 2 and abs(a[4] - b[4]) <= 2
        for a, b in zip(got, wanted)
    )


def create_copies(board, params, *, array):
    from kicad_api.ipc_backend import _footprint_side_is_back, _set_orientation_keep_models
    from kipy.geometry import Angle, Vector2

    try:
        params = normalize_copy_params(params, array=array)
        footprints = list(board.get_footprints())
        used = {fp.reference_field.text.value for fp in footprints}
        used_ids = {item.id.value for fp in footprints for item in [fp, *fp.definition.pads]}
        if array:
            from commands.array_template import library_item

            back = _footprint_side_is_back(board, params.get("layer", "F.Cu"))
            plan = list(_array(params))
            source = library_item(board, params["componentId"], back)
        else:
            reference = params["reference"]
            matches = [fp for fp in footprints if fp.reference_field.text.value == reference]
            if len(matches) != 1:
                raise ValueError(f"Missing or ambiguous source reference: {reference}")
            source = matches[0]
            plan = _duplicates(source, params, used)
        layer = board.get_layer_name(source.layer)
        copies = []
        positions = set()
        for ref, x, y, angle in plan:
            if not ref.strip() or ref in used:
                raise ValueError(f"Invalid or occupied reference: {ref}")
            used.add(ref)
            if max(abs(x), abs(y)) > 2147483647 or not math.isfinite(angle):
                raise ValueError("Invalid position or angle")
            if (x, y) in positions:
                raise ValueError("Multiple copies would share a position")
            positions.add((x, y))
            fp = source.clone()
            for field in ("symbol_path", "symbol_sheet_name", "symbol_sheet_filename", "parent"):
                fp.proto.ClearField(field)
            fp.reference_field.text.value = ref
            if array and params.get("value"):
                fp.value_field.text.value = params["value"]
            fp.position = Vector2.from_xy(x, y)
            if array and back:
                angle = 180 - angle
            _set_orientation_keep_models(fp, Angle.from_degrees(angle % 360))
            if len(fp.definition.items) != len(source.definition.items):
                raise ValueError("Copy would drop footprint items")
            copies.append(fp)
        created = _create(board, copies, used_ids)
        rows = [
            {
                "reference": fp.reference_field.text.value,
                "value": fp.value_field.text.value,
                "footprint": str(fp.definition.id),
                "position": {
                    "x": fp.position.x / 1000000,
                    "y": fp.position.y / 1000000,
                    "unit": "mm",
                },
                "rotation": fp.orientation.degrees,
                "layer": layer,
            }
            for fp in created
        ]
        result = {"success": True, "message": f"Created {len(rows)} components", "components": rows}
        if not array:
            result["component"] = rows[0]
        result["warnings"] = [
            "Check the new footprints before saving: IPC may omit attributes (#569)."
        ]
        return result
    except Exception as exc:
        return {
            "success": False,
            "message": "Failed to create components",
            "errorDetails": str(exc),
        }
