"""Prepare a KiCad SaveCopyOfDocument for a CLI 3D export."""

import json
import re
from pathlib import Path
from typing import Any

# Match only model declarations in the editor's serialized PCB. Do not round-trip
# the whole board through a generic S-expression writer (embedded data, numbers).
_MODEL = re.compile(r'(?m)^(\s*\(model\s+)("(?:[^"\\]|\\.)*")')


def check_output(output: str, source: Path, project: Path) -> None:
    """Protect both the document and its project from the CLI's --force."""
    destination = Path(output).resolve()
    if destination.suffix.lower() in {".kicad_pcb", ".kicad_pro", ".kicad_prl", ".kicad_sch"}:
        raise ValueError("3D output must not overwrite KiCad design files")
    for original in (
        source,
        source.with_suffix(".kicad_pro"),
        source.with_suffix(".kicad_prl"),
        project,
        project.with_suffix(".kicad_prl"),
    ):
        if destination == original.resolve() or (
            destination.exists() and original.exists() and destination.samefile(original)
        ):
            raise ValueError("3D output must not overwrite the open board or project")


def snapshot_for_export(board: Any, directory: str, output: str) -> str:
    doc = board.document
    root = Path(doc.project.path)
    source = root / (doc.board_filename or "board.kicad_pcb")
    project = root / (doc.project.name or source.stem)
    if project.suffix.lower() != ".kicad_pro":
        project = project.with_name(project.name + ".kicad_pro")
    check_output(output, source, project)
    copy = Path(directory) / (source.name if source.suffix == ".kicad_pcb" else "board.kicad_pcb")
    if board.save_as(str(copy)) is False or not copy.is_file() or not copy.stat().st_size:
        raise RuntimeError("KiCad did not create a live board snapshot")

    def rebase(match: re.Match) -> str:
        model = json.loads(match[2]).replace("\\", "/")
        if model.startswith("${KIPRJMOD}/"):
            model = model[len("${KIPRJMOD}/") :]
        elif not model or Path(model).is_absolute() or model.startswith("$") or ":" in model:
            return match[0]
        if not root.is_absolute():
            raise ValueError("Cannot resolve relative 3D model without a project directory")
        return match[1] + json.dumps((root / model).as_posix(), ensure_ascii=False)

    text = copy.read_text(encoding="utf-8")
    rebased = _MODEL.sub(rebase, text)
    if rebased != text:
        copy.write_text(rebased, encoding="utf-8")
    return str(copy)
