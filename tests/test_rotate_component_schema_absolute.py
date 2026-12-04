"""rotate_component sets an absolute angle, and its JSON-RPC schema says so.

The JSON-RPC description used to say the rotation was cumulative, while both
handlers (and the zod schema) set an absolute angle: R3 at 90 degrees with
``angle: 45`` ends at 45, not 135.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

import pcbnew  # noqa: E402  (the conftest stub)
from commands.component import ComponentCommands  # noqa: E402
from schemas.tool_schemas import TOOL_SCHEMAS  # noqa: E402


def test_schema_describes_an_absolute_angle():
    schema = TOOL_SCHEMAS["rotate_component"]
    text = (
        schema["description"] + " " + schema["inputSchema"]["properties"]["angle"]["description"]
    ).lower()

    assert "absolute" in text
    assert "cumulative" not in text


def test_swig_rotate_sets_the_angle_it_is_given():
    footprint = MagicMock()
    board = MagicMock()
    board.FindFootprintByReference.return_value = footprint

    result = ComponentCommands(board=board).rotate_component({"reference": "R3", "angle": 45})

    assert result["success"] is True
    footprint.SetOrientation.assert_called_once()
    footprint.Rotate.assert_not_called()
    pcbnew.EDA_ANGLE.assert_called_with(45, pcbnew.DEGREES_T)
