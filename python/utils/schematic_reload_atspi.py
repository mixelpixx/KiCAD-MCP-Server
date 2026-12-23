"""Reload a schematic that is open in KiCad's Schematic Editor (Linux, AT-SPI).

KiCad 10's IPC API cannot reload a schematic, but File > Revert can, and GTK
exposes menus and dialogs on the accessibility bus. This script activates that
menu item by name; no pointer or keyboard input is synthesised.

It runs as a separate process so a stuck accessibility call can never hang the
MCP server:

    python schematic_reload_atspi.py probe  <root.kicad_sch>
    python schematic_reload_atspi.py reload <root.kicad_sch>

One JSON object is printed: {"state": ...} where state is one of

    absent       no Schematic Editor window shows this project
    clean        open, no unsaved changes
    dirty        open with unsaved changes; never reverted
    reloaded     reverted to the file on disk
    failed       the revert could not be completed (see "detail")
    unavailable  no accessibility bus or bindings (see "detail")
"""

from __future__ import annotations

import gettext
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.subprocess_flags import windows_no_console_flags  # noqa: E402

LOCALE_DIRS = ("/usr/share/locale", "/usr/local/share/locale")
MSG_EDITOR = "Schematic Editor"
MSG_REVERT = "Revert"
MSG_PROMPT = "Revert '%s' (and all sub-sheets) to last version saved?"
MAX_DEPTH = 10


class Labels:
    """The GUI strings needed here, in one language."""

    def __init__(self, lang: Optional[str] = None, base: Optional[Path] = None) -> None:
        catalogs = []
        if lang and base:
            for domain in ("kicad", "wxstd-3.2", "wxstd", "gtk30"):
                mo = base / lang / "LC_MESSAGES" / f"{domain}.mo"
                try:
                    with open(mo, "rb") as f:
                        catalogs.append(gettext.GNUTranslations(f))
                except (OSError, ValueError, UnicodeDecodeError):
                    continue

        def variants(*msgids: str) -> set:
            found = {_plain(m) for m in msgids}
            for cat in catalogs:
                found |= {_plain(cat.gettext(m)) for m in msgids}
            return found

        self.editor = variants(MSG_EDITOR)
        self.revert = variants(MSG_REVERT)
        self.yes = variants("Yes", "&Yes", "_Yes")
        self.no = variants("No", "&No", "_No")
        self.prompts = {MSG_PROMPT} | {cat.gettext(MSG_PROMPT) for cat in catalogs}


def _plain(label: str) -> str:
    """Label without mnemonic markers."""
    return re.sub(r"[&_](?=\w)", "", label or "").strip()


def label_sets() -> Iterator[Labels]:
    """English, then the session language, then every installed KiCad language."""
    yield Labels()
    wanted: List[str] = []
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        for item in os.environ.get(var, "").split(":"):
            item = item.split(".")[0].split("@")[0]
            wanted += [item, item.split("_")[0]] if item else []
    for d in LOCALE_DIRS:
        base = Path(d)
        installed = sorted(p.parent.parent.name for p in base.glob("*/LC_MESSAGES/kicad.mo"))
        first = [w for w in dict.fromkeys(wanted) if w in installed]
        for lang in first + [x for x in installed if x not in first]:
            yield Labels(lang, base)


def split_title(title: str) -> Tuple[bool, str, str]:
    """(unsaved, document, editor name) of a KiCad window title."""
    document, _, editor = title.rpartition("—")
    document = document.strip()
    return document.startswith("*"), document.lstrip("*").strip(), editor.strip()


def title_shows(document: str, stems: List[str]) -> bool:
    """Whether the document part of a title names one of these sheets."""
    return any(document == s or document.startswith((s + " [", s + ".kicad_sch")) for s in stems)


def prompt_matches(text: str, prompts: set, root: Path) -> bool:
    """Whether a dialog text is KiCad's revert question for exactly this file."""
    target = os.path.realpath(root)
    for prompt in prompts:
        head, sep, tail = prompt.partition("%s")
        if sep and text.startswith(head) and text.endswith(tail):
            shown = text[len(head) : len(text) - len(tail)]
            if os.path.isabs(shown) and os.path.realpath(shown) == target:
                return True
    return False


# -- accessibility tree -------------------------------------------------------


def _children(node: Any) -> Iterator[Any]:
    try:
        count = min(node.get_child_count(), 300)
    except Exception:
        return
    for i in range(count):
        try:
            child = node.get_child_at_index(i)
        except Exception:
            continue
        if child is not None:
            yield child


def _role(node: Any) -> str:
    try:
        return node.get_role_name() or ""
    except Exception:
        return ""


def _name(node: Any) -> str:
    try:
        return node.get_name() or ""
    except Exception:
        return ""


def _walk(node: Any, depth: int = 0) -> Iterator[Any]:
    for child in _children(node):
        yield child
        if depth < MAX_DEPTH:
            yield from _walk(child, depth + 1)


def _applications(atspi: Any) -> List[Any]:
    return [
        app
        for app in _children(atspi.get_desktop(0))
        if any(k in _name(app).casefold() for k in ("kicad", "eeschema"))
    ]


def _find_editor(atspi: Any, stems: List[str]) -> Optional[Tuple[Any, Any, Labels]]:
    frames = [
        (app, frame, split_title(_name(frame)))
        for app in _applications(atspi)
        for frame in _children(app)
        if _role(frame) == "frame"
    ]
    frames = [f for f in frames if title_shows(f[2][1], stems)]
    if not frames:
        return None
    for labels in label_sets():
        for app, frame, (_, _, editor) in frames:
            if editor in labels.editor:
                return app, frame, labels
    return None


def _find_revert_item(frame: Any, labels: Labels) -> Optional[Any]:
    for bar in _walk(frame):
        if _role(bar) != "menu bar":
            continue
        for menu in _children(bar):
            for item in _children(menu):
                if _role(item) == "menu item" and _plain(_name(item)) in labels.revert:
                    return item
    return None


def _press(node: Any) -> None:
    try:
        node.get_action_iface().do_action(0)
    except Exception:  # nosec B110
        # A modal dialog keeps KiCad from answering in time; the caller checks
        # the outcome in the accessibility tree.
        pass


def _dialogs(app: Any) -> List[Any]:
    return [w for w in _children(app) if _role(w) in ("alert", "dialog")]


def _answer(app: Any, frame: Any, labels: Labels, root: Path) -> Dict[str, Any]:
    """Answer the revert question if it is open and names exactly this file."""
    for dialog in _dialogs(app):
        nodes = list(_walk(dialog))
        buttons = {_plain(_name(n)): n for n in nodes if _role(n) in ("button", "push button")}
        yes = [n for label, n in buttons.items() if label in labels.yes]
        no = [n for label, n in buttons.items() if label in labels.no]
        asked = [_name(n) for n in nodes if _role(n) == "label"]
        heads = [p.partition("%s")[0] for p in labels.prompts]
        revert = [t for t in asked if any(t.startswith(h) for h in heads)]
        if len(yes) != 1 or len(no) != 1 or not revert:
            continue
        if not any(prompt_matches(t, labels.prompts, root) for t in revert):
            _press(no[0])
            return {"state": "failed", "detail": "the window shows another file"}
        if split_title(_name(frame))[0]:
            # Edits made since the probe would be lost: cancel instead.
            _press(no[0])
            return {"state": "dirty"}
        _press(yes[0])
        return {"state": "answered"}
    return {"state": "waiting"}


def step(mode: str, root: Path) -> Dict[str, Any]:
    """One short look at, or action on, the Schematic Editor."""
    try:
        import gi  # type: ignore[import-not-found]

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # type: ignore[import-not-found]

        Atspi.init()
        Atspi.set_timeout(2000, 4000)
        Atspi.get_desktop(0).get_child_count()
    except Exception as exc:
        return {"state": "unavailable", "detail": f"AT-SPI: {exc}"}

    sheets = [p.stem for p in root.parent.rglob("*.kicad_sch")][:500]
    found = _find_editor(Atspi, list(dict.fromkeys([root.stem, *sheets])))
    if found is None:
        return {"state": "absent"}
    app, frame, labels = found
    if mode == "answer":
        return _answer(app, frame, labels, root)
    if split_title(_name(frame))[0]:
        return {"state": "dirty"}
    if _dialogs(app):
        return {"state": "failed", "detail": "a KiCad dialog is open"}
    item = _find_revert_item(frame, labels)
    if item is None:
        return {"state": "unavailable", "detail": "File > Revert not found in the menu"}
    if mode == "press":
        _press(item)
        return {"state": "pressed"}
    return {"state": "clean"}


def _run_step(mode: str, root: Path, timeout: float = 10.0) -> Dict[str, Any]:
    """Run a step in a fresh process.

    libatspi caches the tree and refreshes it only from an event loop, so a
    process that opened the question does not see it; a new one does.
    """
    try:
        done = subprocess.run(
            [sys.executable, os.path.abspath(__file__), mode, str(root)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=windows_no_console_flags(),
        )
        return json.loads(done.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {"state": "timeout"}
    except (OSError, ValueError, IndexError) as exc:
        return {"state": "unavailable", "detail": f"{mode}: {exc}"}


def reload(root: Path, timeout: float = 20.0) -> Dict[str, Any]:
    """Revert the open schematic to the file on disk and wait until it is shown."""
    pressed = _run_step("press", root)
    if pressed["state"] not in ("pressed", "timeout"):
        return pressed if pressed["state"] != "clean" else {"state": "failed"}
    deadline = time.monotonic() + timeout
    answered = False
    while time.monotonic() < deadline:
        result = _run_step("probe" if answered else "answer", root)
        if answered and result["state"] == "clean":
            return {"state": "reloaded"}
        if not answered:
            if result["state"] == "answered":
                answered = True
            elif result["state"] in ("dirty", "failed", "unavailable"):
                return result
        time.sleep(0.1)
    if answered:
        return {"state": "failed", "detail": "KiCad did not finish the reload in time"}
    return {"state": "failed", "detail": "no revert question appeared"}


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("probe", "reload", "press", "answer"):
        sys.exit("usage: schematic_reload_atspi.py probe|reload <root.kicad_sch>")
    _root = Path(os.path.abspath(sys.argv[2]))
    print(json.dumps(reload(_root) if sys.argv[1] == "reload" else step(sys.argv[1], _root)))
