"""Edit only mandatory footprint fields, preserving pads and schematic links."""

from copy import deepcopy

from commands.ipc_footprint_text import _cancel, _send


def _state(fp):
    # DropCommit can reorder pads and graphics. Compare their complete messages,
    # including UUIDs, without relying on the editor's iteration order.
    proto = deepcopy(fp.proto)
    proto.definition.items.sort(key=lambda item: (item.type_url, item.value))
    return proto


def _read(board, uid, check_target):
    check_target()
    (current,) = board.get_items_by_id([uid])
    if current.id.value != uid.value:
        raise ValueError("Footprint identity changed")
    return _state(current)


def edit_live_fields(board, params, check_target):
    if any(params.get(k) is not None for k in ("footprint", "newFootprint", "newComponentId")):
        raise ValueError("Footprint replacement requires file mode. No fields changed.")
    ref = params.get("reference")
    target = params.get("newReference", ref)
    if not isinstance(ref, str) or not ref.strip() or any(c.isspace() for c in ref):
        raise ValueError("A reference is required")
    if not isinstance(target, str) or not target or any(c.isspace() for c in target):
        raise ValueError("Invalid newReference")
    if "value" in params and (not isinstance(params["value"], str) or not params["value"].strip()):
        raise ValueError("Expected a non-empty value")
    if "newReference" not in params and "value" not in params:
        raise ValueError("Provide newReference or value")
    footprints = list(board.get_footprints())
    matches = [f for f in footprints if f.reference_field.text.value == ref]
    if len(matches) != 1 or not matches[0].id.value:
        raise ValueError(f"Missing or ambiguous reference: {ref}")
    original = matches[0]
    if target != ref and any(
        f.id.value != original.id.value
        and f.reference_field.text.value.casefold() == target.casefold()
        for f in footprints
    ):
        raise ValueError(f"Reference already in use: {target}")
    expected = deepcopy(original)
    changes = []
    for field, text in (
        (expected.reference_field, target),
        (expected.value_field, params.get("value")),
    ):
        if text is not None and field.text.value != text:
            if not field.text.id.value:
                raise ValueError("Missing field UUID")
            field.text.value = text
            changes.append(field)
    result = {
        "success": True,
        "committed": False,
        "message": "Component fields unchanged",
        "component": {
            "reference": target,
            "value": expected.value_field.text.value,
            "footprint": str(expected.definition.id),
        },
    }
    before, after = _state(original), _state(expected)
    if _read(board, original.id, check_target) != before:
        raise ValueError("Component changed before editing; retry")
    if not changes:
        return result
    commit = board.begin_commit()
    try:
        for item in changes:
            _send(board, original, item)
        check_target()
        board.push_commit(commit, f"Edit {ref} fields")
    except Exception as exc:
        # A field may be visible before EndCommit. A matching read alone does
        # not prove that the transaction closed, so never retry the write.
        failure = _cancel(board, commit, exc)
        try:
            observed = _read(board, original.id, check_target)
            if observed == before and failure["committed"] is False:
                return failure
            failure["observedState"] = (
                "requested" if observed == after else "original" if observed == before else "other"
            )
        except Exception as read_error:
            failure["observedState"] = "unknown"
            failure["errorDetails"] += f"; readback: {read_error}"
        failure.update(
            committed=None, message="Edit outcome uncertain. Inspect KiCad before retrying."
        )
        return failure
    try:
        if _read(board, original.id, check_target) != after:
            raise RuntimeError("Footprint differs from the requested state")
    except Exception as exc:
        return {
            "success": False,
            "committed": True,
            "message": "Edit committed but not verified. Inspect KiCad before retrying.",
            "errorDetails": str(exc),
        }
    result.update(committed=True, message=f"Updated {ref}. Use save_project to persist the edit.")
    return result
