"""board/size.py and board/__init__.py carry no pcbnew import of their own.

They used ``pcbnew.BOARD`` only in a type hint. KiCad 11 has no SWIG
bindings, so the import goes; the board they hold is whatever the backend
loaded. The other board modules (layers, outline, view) are separate
entries in #681 and are not checked here.
"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

BOARD_DIR = Path(__file__).resolve().parents[1] / "python" / "commands" / "board"


@pytest.mark.parametrize("name", ["size.py", "__init__.py", "origin.py"])
def test_module_does_not_import_pcbnew(name):
    tree = ast.parse((BOARD_DIR / name).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "pcbnew" not in imported
