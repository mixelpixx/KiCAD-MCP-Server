"""Read pad queries from a live IPC board, without a SWIG board mirror."""

from typing import Any, Dict

from kicad_api.ipc_backend import IPCBoardAPI, ipc_layer_name

_NM = {"mm": 1_000_000, "mil": 25_400, "inch": 25_400_000}


def _convert(point: Any, unit: str) -> Any:
    if point is None or unit == "mm":
        return point
    scale = _NM[unit] / _NM["mm"]
    return {"x": point["x"] / scale, "y": point["y"] / scale, "unit": unit}


def component_pads_reply(component: Dict[str, Any], reference: str, unit: str) -> Dict[str, Any]:
    """The get_component_pads reply, which get_pads(reference=...) shares."""
    pads = component["pads"]
    scale = _NM[unit] / _NM["mm"]
    return {
        "success": True,
        "reference": reference,
        "componentPosition": _convert(component["componentPosition"], unit),
        "padCount": len(pads),
        "pads": [
            {
                **pad,
                "position": _convert(pad["position"], unit),
                "size": _convert(pad["size"], unit),
                # Scalar here, unlike in the other pad queries.
                "drillSize": pad["drillSize"] / scale if pad["drillSize"] is not None else None,
            }
            for pad in pads
        ],
    }


def _single(
    api: IPCBoardAPI, params: Dict[str, Any], unit: str, position_only: bool
) -> Dict[str, Any]:
    reference = params.get("reference") or params.get("ref")
    number = params.get("padName") or params.get("padNumber") or params.get("pad")
    if not reference:
        return {
            "success": False,
            "message": "Missing reference",
            "errorDetails": "reference parameter is required",
        }
    if position_only and not number:
        return {
            "success": False,
            "message": "Missing pad identifier",
            "errorDetails": "padName or padNumber parameter is required",
        }
    component = api.get_component_pads(reference)
    if component is None:
        return {
            "success": False,
            "message": "Component not found",
            "errorDetails": f"Could not find component: {reference}",
        }
    if position_only:
        pads = component["pads"]
        for pad in pads:
            if pad["number"] == str(number):
                return {
                    "success": True,
                    "reference": reference,
                    "padName": pad["number"],
                    "position": _convert(pad["position"], unit),
                    "size": _convert(pad["size"], unit),
                    "net": pad["net"],
                    "netCode": pad["netCode"],
                }
        available = ", ".join(p["number"] for p in pads)
        return {
            "success": False,
            "message": "Pad not found",
            "errorDetails": f"Pad '{number}' not found on {reference}. Available pads: {available}",
        }
    return component_pads_reply(component, reference, unit)


def query_pads(api: IPCBoardAPI, command: str, params: Dict[str, Any]) -> Dict[str, Any]:
    unit = params.get("unit") or "mm"
    if unit not in _NM:
        return {
            "success": False,
            "message": "Invalid unit",
            "errorDetails": f"unit must be one of {sorted(_NM)}, got {unit!r}",
        }
    by_net = command == "get_net_pads"
    if not by_net and (
        command == "get_pad_position" or params.get("reference") or params.get("ref")
    ):
        return _single(api, params, unit, command == "get_pad_position")
    net = params.get("net") if by_net else None
    code = params.get("netCode") if by_net else None
    if by_net and net is None and code is None:
        return {
            "success": False,
            "message": "Missing net",
            "errorDetails": "net or netCode is required",
        }
    refs = set(params.get("refs") or []) if not by_net else set()
    board = api._get_board()
    selected = []
    for fp in board.get_footprints():
        ref = fp.reference_field.text.value
        if refs and ref not in refs:
            continue
        for pad in fp.definition.pads:
            info = pad.net.proto
            if net is not None and net != info.name:
                continue
            pad_code = info.code.value if info.HasField("code") else None
            if code is not None:
                if pad_code is None:
                    return {
                        "success": False,
                        "message": "Numeric net codes unavailable over IPC; use net by name instead.",
                    }
                if code != pad_code:
                    continue
            selected.append((ref, pad, info.name, pad_code))
    rows = []
    if selected:
        # kipy can omit missing boxes. Never shift the remaining boxes onto other pads.
        boxes = board.get_item_bounding_box([item[1] for item in selected])
        if len(boxes) != len(selected):
            raise ValueError("Incomplete pad bounding boxes from KiCad")
        enabled = set(board.get_enabled_layers())
        names = {}
        lookup = getattr(board, "get_layer_name", ipc_layer_name)
        scale = _NM[unit]

        def xy(point: Any) -> Dict[str, Any]:
            return {"x": point.x / scale, "y": point.y / scale, "unit": unit}

        for (ref, pad, name, pad_code), box in zip(selected, boxes):
            stack = pad.padstack
            copper = stack.copper_layers
            drill = stack.drill.diameter
            layers = []
            for layer in stack.layers:
                if layer in enabled:
                    if layer not in names:
                        names[layer] = lookup(layer)
                    layers.append(names[layer])
            left, top, right, bottom = (value / scale for value in api._get_box2_extents(box))
            rows.append(
                {
                    "reference": ref,
                    "name": pad.number,
                    "number": pad.number,
                    "position": xy(pad.position),
                    "net": name,
                    "netCode": pad_code,
                    "layers": layers,
                    "size": xy(copper[0].size) if copper else None,
                    "drillSize": xy(drill) if drill.x > 0 else None,
                    "bbox": {
                        "min_x": left,
                        "min_y": top,
                        "max_x": right,
                        "max_y": bottom,
                        "width": right - left,
                        "height": bottom - top,
                        "unit": unit,
                    },
                }
            )
    result: Dict[str, Any] = {"success": True, "padCount": len(rows), "pads": rows}
    if by_net:
        result.update(net=net, netCode=code, unit=unit)
    return result
