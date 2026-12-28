"""Verify proposed free through vias on a disposable KiCad 11 IPC snapshot."""

import json
import subprocess
import time
from collections import Counter
from pathlib import Path
from uuid import uuid4

from commands.routing_preflight import _full_lists
from utils.kicad_cli import resolve_kicad_cli
from utils.sexpr_format import escape_sexpr_string
from utils.subprocess_flags import windows_no_console_flags

# Include all errors naming proposed vias, plus traditional clearance warnings.
_VIA_TYPES = {
    "assertion_failure",
    "physical_clearance",
    "physical_hole_clearance",
    "clearance",
    "hole_clearance",
    "hole_to_hole",
    "items_not_allowed",
    "shorting_items",
    "copper_edge_clearance",
    "drill_out_of_range",
    "via_diameter",
    "annular_width",
}


def _via_text(uid, via):
    pos = via.position
    net = escape_sexpr_string(via.net.name)
    return (
        f"(via (at {pos.x / 1e6:.6f} {pos.y / 1e6:.6f}) "
        f"(size {via.diameter / 1e6:.6f}) (drill {via.drill_diameter / 1e6:.6f}) "
        f'(layers "F.Cu" "B.Cu") (free yes) (net "{net}") (uuid "{uid}"))\n'
    )


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise RuntimeError("verifyWithDrc: 300 s DRC budget exhausted")
    return seconds


def _violations(cli, path, deadline):
    report = path.with_suffix(".drc.json")
    report.unlink(missing_ok=True)
    try:
        subprocess.run(
            [
                cli,
                "pcb",
                "drc",
                "--all-track-errors",
                "--refill-zones",
                "--format",
                "json",
                "-o",
                str(report),
                str(path),
            ],
            capture_output=True,
            check=True,
            stdin=subprocess.DEVNULL,
            timeout=_remaining(deadline),
            creationflags=windows_no_console_flags(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("verifyWithDrc: 300 s DRC budget exhausted") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(
            f"verifyWithDrc: kicad-cli exited {exc.returncode}: {detail[-400:]}"
        ) from exc
    data = json.loads(report.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("violations"), list):
        raise ValueError("missing DRC violations list")
    for violation in data["violations"]:
        kind = violation["type"]
        if not isinstance(kind, str) or not kind:
            raise ValueError("invalid DRC violation type")
        if kind not in _VIA_TYPES and violation.get("severity") == "warning":
            continue
        items = violation["items"]
        if not isinstance(items, list) or not items:
            raise ValueError(f"no items for {kind}")
        ids = [item["uuid"] for item in items]
        if not all(isinstance(uid, str) and uid for uid in ids):
            raise ValueError(f"invalid item identifier for {kind}")
        yield kind, ids


def verify(path: Path, vias):
    """Consume a private snapshot; return original survivors, rejections and CLI runs.

    Raise rather than authorize a live edit after an incomplete check.
    """
    if not vias:
        return [], [], 0
    deadline = time.monotonic() + 300
    cli = resolve_kicad_cli()
    if not cli:
        raise RuntimeError("verifyWithDrc: kicad-cli not found")
    pending = {str(uuid4()): via for via in vias}
    rejected = []
    runs = 0
    try:
        board = path.read_text(encoding="utf-8").rstrip()
        if not board.startswith("(kicad_pcb") or not board.endswith(")"):
            raise ValueError("invalid board snapshot")
        while pending:
            previous = len(pending)
            counts = Counter()
            with path.open("w", encoding="utf-8") as copy:
                copy.write(board[:-1])
                for uid, via in pending.items():
                    copy.write(_via_text(uid, via))
                copy.write(")\n")
            runs += 1
            for kind, ids in _violations(cli, path, deadline):
                counts[(kind,)] += 1
                for uid in ids:
                    via = pending.pop(uid, None)
                    if via is not None:
                        pos = via.position
                        rejected.append(
                            {"x": round(pos.x / 1e6, 3), "y": round(pos.y / 1e6, 3), "rule": kind}
                        )
            _remaining(deadline)
            # KiCad caps each rule independently. Remove known offenders to
            # expose hidden violations; existing board errors can block progress.
            if not pending or not _full_lists(counts):
                break
            if len(pending) == previous:
                raise RuntimeError("verifyWithDrc: truncated DRC report, no new vias identified")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise RuntimeError(f"verifyWithDrc: snapshot or DRC check failed: {exc}") from exc
    return list(pending.values()), rejected, runs
