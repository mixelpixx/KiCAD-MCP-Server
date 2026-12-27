"""Create a PCB group by member ID without rewriting the footprints."""

from typing import Any, Dict


def _groups(board):
    from kipy.board import KiCadObjectType

    # get_groups() also fetches every member of every group. Only IDs are needed.
    return board.get_items(types=[KiCadObjectType.KOT_PCB_GROUP])


def _matches(group, name, ids):
    members = [member.value for member in group.proto.items]
    return group.name == name and len(members) == len(ids) and set(members) == ids


def _rollback(board, commit, error):
    try:
        board.drop_commit(commit)
    except Exception as exc:
        return {
            "success": False,
            "committed": None,
            "message": "Group rollback unconfirmed. Inspect KiCad before retrying.",
            "errorDetails": f"{error}; rollback: {exc}",
        }
    return {
        "success": False,
        "committed": False,
        "message": "Group creation cancelled",
        "errorDetails": str(error),
    }


def group_live(board: Any, params: Dict[str, Any], check_target) -> Dict[str, Any]:
    from kipy.board_types import Group

    refs = params.get("references")
    if (
        not isinstance(refs, list)
        or not refs
        or not all(isinstance(r, str) and r.strip() for r in refs)
    ):
        return {
            "success": False,
            "message": "references must be a non-empty list of reference designators",
        }
    name = params.get("groupName")
    if not isinstance(name, str) or not name.strip():
        return {"success": False, "message": "groupName is required"}

    unique = list(dict.fromkeys(refs))
    wanted = set(unique)
    found = {}
    for fp in board.get_footprints():
        ref = fp.reference_field.text.value
        if ref not in wanted:
            continue
        if ref in found:
            return {"success": False, "message": f"Ambiguous component: {ref}"}
        found[ref] = fp
    missing = [ref for ref in unique if ref not in found]
    if missing:
        return {
            "success": False,
            "message": f"Component(s) not found: {', '.join(missing)}; no group was created",
            "missing": missing,
        }
    ids = {fp.id.value for fp in found.values()}
    if not all(ids) or len(ids) != len(unique):
        return {"success": False, "message": "Missing or duplicate footprint IDs"}

    groups = _groups(board)
    parents = {
        member.value: group.name or group.id.value
        for group in groups
        for member in group.proto.items
    }
    grouped = [
        f"{r} (in {parents[found[r].id.value]})" for r in unique if found[r].id.value in parents
    ]
    if grouped:
        return {
            "success": False,
            "message": f"Already in a group: {', '.join(grouped)}; no group was created",
        }

    group = Group()
    group.proto.name = name
    group.items = [found[ref] for ref in unique]
    check_target()
    commit = board.begin_commit()
    try:
        (created,) = board.create_items([group])
        uid = created.id.value
        if (
            not uid
            or uid in ids
            or any(g.id.value == uid for g in groups)
            or not _matches(created, name, ids)
        ):
            raise ValueError("KiCad did not create the requested group and membership")
    except Exception as exc:
        return _rollback(board, commit, exc)

    # KiCad does not list a new group until EndCommit. A lost reply alone
    # cannot tell us whether the group is already on the board.
    push_error = None
    try:
        board.push_commit(commit, "Group components")
    except Exception as exc:
        push_error = exc
    try:
        check_target()
        current = _groups(board)
        actual = next((g for g in current if g.id.value == uid), None)
        if actual is None:
            if push_error is not None:
                return _rollback(board, commit, push_error)
            raise ValueError("Created group not found after commit")
        if not _matches(actual, name, ids) or any(
            member.value in ids for g in current if g.id.value != uid for member in g.proto.items
        ):
            return {
                "success": False,
                "committed": True,
                "uuid": uid,
                "message": "Unexpected group membership. Inspect the group in KiCad before saving.",
            }
    except Exception as exc:
        return {
            "success": False,
            "committed": True if push_error is None else None,
            "uuid": uid,
            "message": "Could not verify the group. Inspect KiCad before retrying.",
            "errorDetails": str(exc),
        }

    return {
        "success": True,
        "committed": True,
        "message": f"Grouped {len(unique)} components as '{name}'. Use save_project to persist the change.",
        "groupName": name,
        "references": unique,
        "uuid": uid,
    }
