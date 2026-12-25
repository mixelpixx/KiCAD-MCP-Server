"""Server routing coverage, separate from the standalone footprint converter."""

import logging
from pathlib import Path

import sexpdata
from PIL import Image


def test_route_crops_transparency_and_scales_visible_ink(tmp_path):
    from kicad_interface import KiCADInterface

    png = tmp_path / "logo.png"
    image = Image.new("RGBA", (12, 8), (255, 255, 255, 0))
    image.paste((180, 180, 180, 255), (1, 2, 9, 6))
    image.save(png)
    params = {
        "imagePath": str(png),
        "libraryPath": str(tmp_path / "Art.pretty"),
        "name": "Logo",
        "width": 15,
        "threshold": 170,
        "invert": True,
        "layer": "B.SilkS",
    }
    iface = KiCADInterface()
    result = iface.handle_command("create_footprint_from_image", params)
    assert result["success"], result
    assert result["height"] == 7.5
    path = tmp_path / "Art.pretty" / "Logo.kicad_mod"
    assert Path(result["path"]) == path
    content = path.read_text(encoding="utf-8")
    [polygon] = [item for item in sexpdata.loads(content)[2:] if str(item[0]) == "fp_poly"]
    fields = {str(field[0]): field[1:] for field in polygon[1:]}
    assert fields["layer"] == ["B.SilkS"]
    assert str(fields["fill"][0]) == "yes"
    assert [(x, y) for _, x, y in fields["pts"]] == [
        (-7.5, -3.75),
        (-7.5, 3.75),
        (7.5, 3.75),
        (7.5, -3.75),
    ]
    assert "exclude_from_bom" in content and "exclude_from_pos_files" in content
    assert "(gr_poly" not in content and "(pad " not in content
    params["threshold"] = 200
    params["overwrite"] = True
    failed = iface.handle_command("create_footprint_from_image", params)
    assert not failed["success"] and "foreground" in failed["message"]
    assert path.read_text(encoding="utf-8") == content


def test_route_logs_the_error_it_returns(tmp_path, caplog):
    from kicad_interface import KiCADInterface

    caplog.set_level(logging.ERROR, logger="kicad_interface")
    result = KiCADInterface().handle_command(
        "create_footprint_from_image",
        {
            "imagePath": str(tmp_path / "missing.png"),
            "libraryPath": str(tmp_path / "Art.pretty"),
            "name": "Logo",
            "width": 10,
        },
    )
    assert not result["success"]
    assert any(
        "create_footprint_from_image" in r.getMessage() and result["message"] in r.getMessage()
        for r in caplog.records
    )
