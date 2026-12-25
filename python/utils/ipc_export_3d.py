"""Prepare a KiCad SaveCopyOfDocument for a CLI 3D export."""

import json
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from utils.ipc_snapshot import board_snapshot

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


@contextmanager
def snapshot_for_export(board: Any, output: str) -> Iterator[str]:
    doc = board.document
    root = Path(doc.project.path)
    source = root / (doc.board_filename or "board.kicad_pcb")
    project = root / (doc.project.name or source.stem)
    if project.suffix.lower() != ".kicad_pro":
        project = project.with_name(project.name + ".kicad_pro")
    check_output(output, source, project)
    with board_snapshot(board) as copy:
        _rebase_models(copy, root)
        yield str(copy)


def _rebase_models(copy: Path, root: Path) -> None:
    def rebase(match: re.Match) -> str:
        model = json.loads(match[2]).replace("\\", "/")
        if model.startswith(("${KIPRJMOD}/", "$(KIPRJMOD)/")):
            model = model[len("${KIPRJMOD}/") :]
        elif not model or Path(model).is_absolute() or model.startswith("$") or ":" in model:
            return match[0]
        if not root.is_absolute():
            raise ValueError("Cannot resolve relative 3D model without a project directory")
        # Leave missing relative files to KiCad's 3D library search.
        if not (root / model).is_file():
            return match[0]
        return match[1] + json.dumps((root / model).as_posix(), ensure_ascii=False)

    text = copy.read_text(encoding="utf-8")
    rebased = _MODEL.sub(rebase, text)
    if rebased != text:
        copy.write_bytes(rebased.encode("utf-8"))
