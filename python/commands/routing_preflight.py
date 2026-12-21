"""Check translated copper on a disposable board before touching the editor."""

import json
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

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
            # Count individual findings, not just totals: a removed error must
            # not mask a newly introduced short elsewhere on the board.
            items = tuple(sorted(item["uuid"] for item in entry["items"]))
            pos = json.dumps(entry.get("pos"), sort_keys=True)
            errors[(entry["type"], entry.get("layer"), items, pos)] += 1
    return errors


def _snapshot(board, root, name):
    root.mkdir()
    path = root / name
    if board.save_as(str(path), include_project=True) is False or not path.is_file():
        raise RuntimeError("KiCad did not create a PCB snapshot")
    if not path.with_suffix(".kicad_pro").is_file():
        raise RuntimeError("Missing project settings for routing DRC")
    doc = board.document
    rules = Path(doc.project.path) / (doc.project.name + ".kicad_dru")
    if rules.is_file():
        shutil.copyfile(rules, path.with_suffix(".kicad_dru"))
    return path


def _copper(board, geometry):
    return {i.id.value: geometry(i) for i in [*board.get_tracks(), *board.get_vias()]}


def _candidate(cli, root, before, copies, geometry):
    from kipy import KiCad

    socket = root / "routing.sock"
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
        after = _snapshot(trial, root / "after", before.name)
        return after, verified
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def preflight(board, copies, geometry):
    cli = resolve_kicad_cli()
    if not cli:
        raise RuntimeError("Live routing copy requires KiCad 11 kicad-cli for DRC")
    name = Path(board.document.board_filename).name
    if not name.endswith(".kicad_pcb"):
        raise ValueError("A named board is required for routing DRC")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        before = _snapshot(board, root / "before", name)
        baseline = _check(cli, before)
        after, verified = _candidate(cli, root, before, copies, geometry)
        candidate = _check(cli, after)
        added = Counter()
        for key, count in (candidate - baseline).items():
            added[key[0]] += count
        result = {
            "routingVerified": verified,
            "baselineErrors": sum(baseline.values()),
            "candidateErrors": sum(candidate.values()),
            "newErrors": dict(added),
        }
        if not added:
            current = _snapshot(board, root / "current", name)
            for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
                a, b = before.with_suffix(ext), current.with_suffix(ext)
                if a.exists() != b.exists() or (a.exists() and a.read_bytes() != b.read_bytes()):
                    raise RuntimeError("PCB or project changed during DRC; retry the copy")
        return result
