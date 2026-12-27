"""Check translated copper on a disposable board before touching the editor."""

import json
import shutil
import subprocess
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from utils.ipc_snapshot import board_snapshot
from utils.kicad_cli import resolve_kicad_cli
from utils.subprocess_flags import windows_no_console_flags


def _check(cli, path):
    report = path.with_suffix(".json")
    proc = subprocess.run(
        [
            cli,
            "pcb",
            "drc",
            "--format",
            "json",
            "--severity-error",
            "--all-track-errors",
            "--refill-zones",
            "-o",
            str(report),
            str(path),
        ],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
        timeout=210,
    )
    if proc.returncode or not report.is_file():
        raise RuntimeError(f"KiCad DRC failed: {(proc.stderr or proc.stdout)[-500:]!r}")
    data = json.loads(report.read_bytes())
    errors = Counter()
    for group in ("violations", "unconnected_items"):
        for entry in data[group]:
            # KiCad can move the closest endpoint from a pad to a new track
            # without opening a connection. Keep nested brackets in bus nets.
            if entry["type"] == "unconnected_items" and entry["items"]:
                description = entry["items"][0].get("description", "")
                net = description.partition("[")[2].rpartition("]")[0]
                if net:
                    errors[(entry["type"], net)] += 1
                    continue
            # Unknown nets fall back to the strict item identity check.
            # Count individual findings, not just totals: a removed error must
            # not mask a newly introduced short elsewhere on the board.
            items = tuple(sorted(item["uuid"] for item in entry["items"]))
            pos = json.dumps(entry.get("pos"), sort_keys=True)
            errors[(entry["type"], entry.get("layer"), items, pos)] += 1
    return errors


def _snapshot(board, stack):
    path = stack.enter_context(board_snapshot(board))
    if not path.with_suffix(".kicad_pro").is_file():
        raise RuntimeError("Missing project settings for routing DRC")
    doc = board.document
    rules = Path(doc.project.path) / (doc.project.name + ".kicad_dru")
    if rules.is_file():
        shutil.copyfile(rules, path.with_suffix(".kicad_dru"))
    return path


def _copper(board, geometry):
    return {i.id.value: geometry(i) for i in [*board.get_tracks(), *board.get_vias()]}


def _candidate(cli, stack, before, copies, geometry):
    from kipy import KiCad

    socket = before.parent / "routing.sock"
    proc = subprocess.Popen(
        [cli, "api-server", "--socket", str(socket), str(before)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
    )
    try:
        deadline = time.monotonic() + 12
        while True:
            if proc.poll() is not None:
                raise RuntimeError("KiCad 11 api-server failed to load the routing snapshot")
            try:
                client = KiCad(socket_path=f"ipc://{socket}", timeout_ms=3000)
                trial = client.get_board()
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timeout opening the routing snapshot")
                time.sleep(0.1)
        doc = trial.document
        if (Path(doc.project.path) / doc.board_filename).resolve() != before.resolve():
            raise RuntimeError("Unexpected document for trial routing")
        original = _copper(trial, geometry)
        created = trial.create_items([item.clone() for item in copies])
        if len(created) != len(copies):
            raise RuntimeError("Incomplete routing on the trial board")
        actual = _copper(trial, geometry)
        added = {key: value for key, value in actual.items() if key not in original}
        verified = (
            set(added) == {item.id.value for item in created}
            and Counter(added.values()) == Counter(map(geometry, copies))
            and all(actual.get(key) == value for key, value in original.items())
        )
        after = _snapshot(trial, stack)
        return after, verified
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def _full_lists(report):
    # KiCad 11 RC1 stops listing these two types at 499 entries, and the others at 199.
    limits = {"clearance": 499, "unconnected_items": 499}
    totals = Counter()
    for key, count in report.items():
        totals[key[0]] += count
    return {kind for kind, count in totals.items() if count >= limits.get(kind, 199)}


def preflight(board, copies, geometry):
    cli = resolve_kicad_cli()
    if not cli:
        raise RuntimeError("Live routing copy requires KiCad 11 kicad-cli for DRC")
    name = Path(board.document.board_filename).name
    if not name.endswith(".kicad_pcb"):
        raise ValueError("A named board is required for routing DRC")
    with ExitStack() as stack:
        before = _snapshot(board, stack)
        baseline = _check(cli, before)
        after, verified = _candidate(cli, stack, before, copies, geometry)
        candidate = _check(cli, after)
        full = _full_lists(baseline) | _full_lists(candidate)
        blockers = full - {"unconnected_items"}
        if blockers:
            raise RuntimeError(
                "DRC lists too many errors to compare safely: " + ", ".join(sorted(blockers))
            )
        added = Counter()
        for key, count in (candidate - baseline).items():
            if key[0] not in full:
                added[key[0]] += count
        result = {
            "routingVerified": verified,
            "baselineErrors": sum(baseline.values()),
            "candidateErrors": sum(candidate.values()),
            "newErrors": dict(added),
        }
        if full:
            result["warnings"] = [
                "Skipped comparison of unconnected items: KiCad's report may be truncated. "
                "Check connectivity in KiCad before saving."
            ]
        if not added:
            current = _snapshot(board, stack)
            for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
                a, b = before.with_suffix(ext), current.with_suffix(ext)
                if a.exists() != b.exists() or (a.exists() and a.read_bytes() != b.read_bytes()):
                    raise RuntimeError("PCB or project changed during DRC; retry the copy")
        return result
