"""KiCad 11 Specctra export. No SWIG or running editor required for files."""

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from commands.freerouting import (
    DSN_NAME,
    _append_to_structure,
    _dsn_layer_names,
    dsn_quote,
    dsn_unquote,
)
from utils.ipc_snapshot import board_snapshot
from utils.kicad_cli import resolve_kicad_cli
from utils.project_netclasses import load_project_net_classes
from utils.subprocess_flags import windows_no_console_flags


def _um(nm: int) -> str:
    return f"{nm / 1000:.3f}".rstrip("0").rstrip(".")


def _extra_outlines(board):
    """KiCad serializes only the first outline of a multi-outline rule area."""
    from kicad_api.ipc_backend import ipc_layer_name

    lines = []
    for zone in board.get_zones():
        if not zone.is_rule_area():
            continue
        polygons = zone.proto.outline.polygons
        if len(polygons) < 2:
            continue
        rules = zone.proto.rule_area_settings
        tracks, vias = rules.keepout_tracks, rules.keepout_vias
        if not (tracks or vias):
            continue
        kind = "keepout" if tracks and vias else ("wire_keepout" if tracks else "via_keepout")
        for layer in zone.layers:
            if not ipc_layer_name(layer).endswith(".Cu"):
                continue
            name = board.get_layer_name(layer)
            for polygon in polygons[1:]:
                nodes = polygon.outline.nodes
                if len(nodes) < 3 or not all(n.HasField("point") for n in nodes):
                    raise ValueError("Cannot export an incomplete or curved keepout outline")
                points = " ".join(f"{_um(n.point.x_nm)} {_um(-n.point.y_nm)}" for n in nodes)
                lines.append((name, f'    ({kind} "" (polygon {dsn_quote(name)} 0 {points}))'))
    return sorted(lines)


def _classes(text: str, project: Path, original: Path) -> Dict[str, Any]:
    emitted = {
        dsn_unquote(name) for name in re.findall(r"(?m)^\s*\(class\s+(" + DSN_NAME + ")", text)
    }
    emitted.discard("kicad_default")
    result: Dict[str, Any] = {"applied": sorted(emitted)}
    settings = load_project_net_classes(str(project))
    if settings is None:
        result["warning"] = "No .kicad_pro found; project rules are unavailable"
    else:
        result["projectFile"] = str(original.with_suffix(".kicad_pro"))
        # KiCad 11 also emits composite classes such as "Power,Default".
        defined = {c["name"] for c in settings["classes"]} - {"Default"}
        members = {
            part for name in emitted for part in ([name] if name in defined else name.split(","))
        }
        result["applied"] = sorted(defined & members)
        missing = defined - members
        if missing:
            result["warning"] = "Classes not emitted (possibly unused): " + ", ".join(
                sorted(missing)
            )
    return result


def _export(cli, source, original, output, outlines=None):
    project = source.with_suffix(".kicad_pro")
    if outlines is not None and not project.is_file():
        raise ValueError("KiCad did not include project settings in the snapshot")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        # A fresh file avoids stale success and leaves existing exports intact on failure.
        tmp = Path(folder) / "export.dsn"
        proc = subprocess.run(
            [cli, "pcb", "export", "specctra", "-o", str(tmp), str(source)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=360,
            creationflags=windows_no_console_flags(),
        )
        if proc.returncode or not tmp.is_file():
            raise RuntimeError(
                f"Specctra export failed (exit {proc.returncode}): {(proc.stderr or proc.stdout)[-500:]}"
            )
        text = tmp.read_text(encoding="utf-8")
        layers = _dsn_layer_names(text)
        if (
            not text.startswith("(pcb ")
            or not layers
            or "(network" not in text
            or not text.rstrip().endswith(")")
        ):
            raise ValueError("Invalid Specctra output")
        # The CLI includes its output path in the design name. Do not leak the staging path.
        text = "(pcb " + dsn_quote(output.name) + "\n" + text.split("\n", 1)[1]
        classes = _classes(text, project, original)
        lines = []
        for name, line in outlines or []:
            if name not in layers:
                raise ValueError(f"Unknown DSN copper layer: {name}")
            lines.append(line)
        if lines:
            patched = _append_to_structure(text, lines)
            if patched == text:
                raise ValueError("Could not append rule-area outlines")
            text = patched
        tmp.write_bytes(text.encode("utf-8"))
        size = tmp.stat().st_size
        os.replace(tmp, output)
    return {
        "success": True,
        "message": f"Exported DSN to {output}",
        "path": str(output),
        "size_bytes": size,
        "netClasses": classes,
        "keepoutOutlinesAdded": len(lines),
        "source": "ipc_snapshot" if outlines is not None else "saved_file",
    }


def export_specctra(
    source: Path, params: Dict[str, Any], board: Optional[Any] = None
) -> Dict[str, Any]:
    try:
        # kicad-cli expands "~" itself, so the two would look in different places.
        output = Path(params.get("outputPath") or source.with_suffix(".dsn")).expanduser()
        if source.suffix.lower() != ".kicad_pcb" or not source.is_absolute():
            raise ValueError("Expected an absolute path to a named KiCad board")
        if output.suffix.lower() != ".dsn" or any(c in output.name for c in '\r\n"'):
            raise ValueError("Choose a .dsn output file")
        if output.is_symlink() or (output.exists() and not output.is_file()):
            raise ValueError("Expected a regular DSN output file")
        cli = resolve_kicad_cli()
        if not cli:
            raise RuntimeError("KiCad 11 kicad-cli is required for Specctra export")
        if board is None:
            if not source.is_file():
                raise ValueError(f"Board file not found: {source}")
            return _export(cli, source, source, output)
        # Supplemental polygons are not in the serialized file. Freeze their
        # coordinates across SaveCopy and never consult the editor after export.
        outlines = _extra_outlines(board)
        with board_snapshot(board, include_project=True) as copy:
            if outlines != _extra_outlines(board):
                raise RuntimeError("Keepouts changed during the board snapshot; retry export")
            return _export(cli, copy, source, output, outlines)
    except Exception as exc:
        return {"success": False, "message": "DSN export failed", "errorDetails": str(exc)}
