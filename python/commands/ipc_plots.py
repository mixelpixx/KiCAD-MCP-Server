"""Plot a disposable copy of the live PCB, without importing the SWIG plotters."""

import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict

import sexpdata
from utils.ipc_snapshot import board_snapshot
from utils.kicad_cli import kicad_cli_not_found_message, resolve_kicad_cli
from utils.paren_match import match_paren
from utils.subprocess_flags import windows_no_console_flags

_PAPER_NAMES = {
    "A4": "A4",
    "A3": "A3",
    "A2": "A2",
    "A1": "A1",
    "A0": "A0",
    "Letter": "USLetter",
    "Legal": "USLegal",
    "Tabloid": "USLedger",
}


def _layers(text, requested):
    # The snapshot has both canonical CLI names and user-visible aliases. Read
    # only its layer table, not a second (possibly newer) version over IPC.
    match = re.search(r"(?m)^\s*\(layers\s", text)
    if not match:
        raise ValueError("Missing PCB layer table")
    start = text.index("(", match.start())
    end = match_paren(text, start)
    table = sexpdata.loads(text[start : end + 1])[1:]
    names = [entry[1] for entry in table]
    aliases = {name.casefold(): name for name in names}
    for entry in table:
        if len(entry) > 3 and entry[3]:
            if aliases.setdefault(entry[3].casefold(), entry[1]) != entry[1]:
                raise ValueError(f"Ambiguous layer name: {entry[3]}")
    selected = []
    for layer in requested or names:
        canonical = aliases.get(layer.casefold())
        if not canonical or "," in canonical:
            raise ValueError(f"Unknown or disabled layer: {layer}")
        if canonical not in selected:
            selected.append(canonical)
    if not selected:
        raise ValueError("No layer to plot")
    return selected


def _hide_labels(text):
    # SVG lacks PDF's --exclude-refdes/--exclude-value. Match the old plotter:
    # suppress reference and value fields, not footprint graphics or pads.
    parts = []
    last = 0
    for match in re.finditer(r'(?m)^[ \t]*(\(property "(?:Reference|Value)" )', text):
        start = match.start(1)
        end = match_paren(text, start)
        if end < 0:
            raise ValueError("Unterminated footprint field")
        field = text[start:end]
        if "(hide yes)" not in field:
            parts.append(text[last:start])
            parts.append(field.replace("(hide no)", "") + " (hide yes)")
            last = end
    return "".join(parts) + text[last:]


def _run(cli, source, kind, output, options):
    result = subprocess.run(
        [cli, "pcb", "export", kind, "--output", str(output), *options, str(source)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
        # Leave room in the 600 s worker budget for the 60 s snapshot,
        # a separate drill export after Gerbers and publication/cleanup.
        timeout=120 if kind == "drill" else 360,
    )
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout or f"{kind} export failed")


def _gerbers(cli, source, stage, target, layers, params):
    options = ["--layers", ",".join(layers), "--subtract-soldermask", "--check-zones"]
    if not params.get("useProtelExtensions"):
        options.append("--no-protel-ext")
    aux = params.get("useAuxOrigin", False)
    if aux:
        options.append("--use-drill-file-origin")
    _run(cli, source, "gerbers", stage, options)
    jobs = list(stage.glob("*.gbrjob")) if params.get("generateMapFile") else []
    plots = [p for p in stage.iterdir() if p.suffix != ".gbrjob"]
    if len(plots) != len(layers) or (params.get("generateMapFile") and not jobs):
        raise RuntimeError("KiCad did not produce all requested Gerbers or job file")
    drills = []
    if params.get("generateDrillFiles", params.get("includeDrillFiles", True)):
        _run(
            cli,
            source,
            "drill",
            stage,
            [
                "--format",
                "excellon",
                "--drill-origin",
                "plot" if aux else "absolute",
                "--excellon-separate-th",
            ],
        )
        drills = sorted(stage.glob("*.drl"))
        if not drills:
            raise RuntimeError("KiCad did not produce drill files")
    outputs = plots + jobs + drills
    if any(not p.is_file() or not p.stat().st_size for p in outputs):
        raise RuntimeError("Empty plot output")
    if not jobs:
        for job in stage.glob("*.gbrjob"):
            job.unlink()
    # Publish a complete set in one rename. Never mix revisions, or leave old
    # drills in a new export. Windows cannot rename over an empty directory.
    if target.exists():
        target.rmdir()
    os.replace(stage, target)
    return {
        "success": True,
        "message": "Exported Gerber files",
        "outputDir": str(target),
        "files": {
            "gerber": layers,
            "drill": [p.name for p in drills],
            "map": [p.name for p in jobs],
        },
    }


def plot_live(board: Any, kind: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Use one SaveCopyOfDocument for all layers and drills of a request."""
    try:
        key = "outputDir" if kind == "gerber" else "outputPath"
        if not params.get(key):
            raise ValueError(f"{key} parameter is required")
        target = Path(os.path.abspath(os.path.expanduser(params[key])))
        if kind != "gerber" and target.suffix.lower().startswith(".kicad_"):
            raise ValueError("Plot output must not overwrite KiCad design files")
        cli = resolve_kicad_cli()
        if not cli:
            raise RuntimeError(kicad_cli_not_found_message())
        if (
            kind == "gerber"
            and target.exists()
            and (target.is_symlink() or not target.is_dir() or any(target.iterdir()))
        ):
            raise ValueError("Live Gerber export requires a new or empty output directory")
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        # Stage on the destination filesystem. A CLI failure or an old output
        # must never be mistaken for a freshly generated plot.
        with board_snapshot(board) as source, TemporaryDirectory(dir=parent) as staging:
            stage = Path(staging) / "plots"
            stage.mkdir()
            text = source.read_text(encoding="utf-8")
            layers = _layers(text, params.get("layers"))
            if kind == "gerber":
                return _gerbers(cli, source, stage, target, layers, params)
            options = ["--mode-single", "--layers", ",".join(layers)]
            info = {"path": str(target), "requestedPath": str(target), "layers": layers}
            if kind == "pdf":
                mode = params.get("colorMode", "color")
                if mode not in ("color", "black_white"):
                    raise ValueError("colorMode must be 'color' or 'black_white'")
                if params.get("frameReference", True):
                    options.append("--include-border-title")
                # Keep the board's orientation and custom dimensions by default.
                # Autoscale even on the original sheet: outlines can extend outside it.
                options.extend(["--scale", "0"])
                paper = re.search(r'(?m)^[ \t]*(\(paper\s+"([^"]+)"[^)]*\))', text)
                if not paper:
                    raise ValueError("PCB snapshot has no paper setting")
                page = params.get("pageSize")
                if page is not None:
                    if page not in _PAPER_NAMES:
                        raise ValueError("Unsupported pageSize")
                    updated = (
                        text[: paper.start(1)]
                        + f'(paper "{_PAPER_NAMES[page]}")'
                        + text[paper.end(1) :]
                    )
                    source.write_bytes(updated.encode("utf-8"))
                info["pageSize"] = page or paper[2]
            else:
                options.append("--exclude-drawing-sheet")
                if not params.get("includeComponents", True):
                    source.write_bytes(_hide_labels(text).encode("utf-8"))
            if params.get(
                "blackAndWhite", kind == "pdf" and params.get("colorMode") == "black_white"
            ):
                options.append("--black-and-white")
            output = stage / f"plot.{kind}"
            _run(cli, source, kind, output, options)
            if not output.is_file() or not output.stat().st_size:
                raise RuntimeError("KiCad did not write the requested plot")
            os.replace(output, target)
            return {"success": True, "message": f"Exported {kind.upper()} file", "file": info}
    except Exception as exc:
        return {"success": False, "message": f"Failed to export {kind}", "errorDetails": str(exc)}
