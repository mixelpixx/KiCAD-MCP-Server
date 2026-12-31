"""The attribute type get_footprint_info reports, read from the (attr ...) token."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from parsers.kicad_mod_parser import parse_kicad_mod  # noqa: E402


@pytest.mark.parametrize(
    "attr,expected",
    [
        ("smd", "smd"),
        ("through_hole exclude_from_bom", "through_hole"),
        ("exclude_from_pos_files exclude_from_bom", "unspecified"),
        ("board_only exclude_from_pos_files exclude_from_bom", "unspecified"),
    ],
)
def test_attribute_type_is_not_a_flag(tmp_path: Path, attr: str, expected: str) -> None:
    mod = tmp_path / "X.kicad_mod"
    mod.write_text(f'(footprint "X"\n  (attr {attr})\n)\n', encoding="utf-8")
    parsed = parse_kicad_mod(str(mod))
    assert parsed is not None
    assert parsed["attributes"]["type"] == expected
    assert parsed["attributes"]["exclude_from_bom"] == ("exclude_from_bom" in attr)
