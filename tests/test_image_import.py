"""Regression tests for #230, from raster pixels to KiCad silkscreen."""

import base64
import io
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import sexpdata
from commands import image_import
from commands.image_import import create_footprint_from_image
from PIL import Image


def _image(tmp_path, rows):
    path = tmp_path / "logo.png"
    image = Image.new("L", (len(rows[0]), len(rows)))
    image.putdata([0 if c == "#" else 255 for row in rows for c in row])
    image.save(path)
    return str(path)


def _footprint(text):
    """The (footprint ...) node, at the top level or, from KiCad 10.99's
    `fp upgrade`, inside a (kicad_footprint_lib ...) container."""
    tree = sexpdata.loads(text)
    if str(tree[0]) == "footprint":
        return tree
    return next(item for item in tree[1:] if isinstance(item, list) and str(item[0]) == "footprint")


def _polygons(path, layer="F.SilkS"):
    footprint = _footprint(Path(path).read_text(encoding="utf-8"))
    polygons = []
    for item in footprint[2:]:
        if str(item[0]) == "fp_poly":
            fields = {str(field[0]): field[1:] for field in item[1:]}
            assert fields["layer"] == [layer]
            assert str(fields["fill"][0]) == "yes"
            polygons.append([(x, y) for _, x, y in fields["pts"]])
    return polygons


def _contains(poly, x, y):
    # Even-odd ray crossing at the original pixel centre.
    inside = False
    for (a, b), (c, d) in zip(poly, poly[1:] + poly[:1]):
        if (b > y) != (d > y) and x < a + (c - a) * (y - b) / (d - b):
            inside = not inside
    return inside


@pytest.mark.parametrize(
    "rows",
    [
        ["#####", "#...#", "#####", "#...#", "#####"],  # two holes
        ["#######", "#.....#", "#.###.#", "#.#.#.#", "#.###.#", "#.....#", "#######"],
        ["#..#", ".##.", "#..#"],  # corner contacts
        ["##.....", ".###...", "..###..", "...###.", ".....##"],  # slopes
        ["########", "...#.#..", ".###.###", "##...#.."],  # wide steps, splits and merges
    ],
)
def test_footprint_matches_every_pixel_centre(tmp_path, rows):
    w, h = len(rows[0]), len(rows)
    result = create_footprint_from_image(_image(tmp_path, rows), str(tmp_path / "Art"), "Logo", w)
    polygons = _polygons(result["path"])
    assert len(polygons) == result["polygonCount"] > 0
    for y, row in enumerate(rows):
        for x, pixel in enumerate(row):
            coverage = sum(_contains(p, x + 0.5 - w / 2, y + 0.5 - h / 2) for p in polygons)
            assert coverage == int(pixel == "#"), (x, y)


def test_fresh_process_without_pcbnew(tmp_path):
    # conftest supplies a pcbnew stub, which would mask eager package imports.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """import sys
sys.modules["pcbnew"] = None
from commands.image_import import create_footprint_from_image
create_footprint_from_image(sys.argv[1], sys.argv[2], "Logo", 5)
""",
            _image(tmp_path, ["##"]),
            str(tmp_path / "Art.pretty"),
        ],
        cwd=Path(__file__).resolve().parents[1] / "python",
        check=True,
        timeout=30,
    )
    assert _polygons(tmp_path / "Art.pretty" / "Logo.kicad_mod")


def test_jpeg_and_overwrite_protection(tmp_path):
    jpg = tmp_path / "logo.jpg"
    Image.new("L", (24, 12), 0).save(jpg)
    args = (str(jpg), str(tmp_path / "Art"), "Logo")
    path = Path(create_footprint_from_image(*args, width=12)["path"])
    original = path.read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        create_footprint_from_image(*args, width=10)
    assert path.read_bytes() == original
    create_footprint_from_image(*args, width=10, overwrite=True)
    assert max(x for x, _ in _polygons(path)[0]) == 5


def test_dotted_library_names_do_not_overwrite_each_other(tmp_path):
    image = _image(tmp_path, ["##"])
    first = create_footprint_from_image(image, str(tmp_path / "Brand.v1"), "Logo", 5)
    original = Path(first["path"]).read_bytes()
    second = create_footprint_from_image(
        image, str(tmp_path / "Brand.v2"), "Logo", 10, overwrite=True
    )
    assert Path(first["path"]).read_bytes() == original
    assert Path(first["path"]) == tmp_path / "Brand.v1.pretty" / "Logo.kicad_mod"
    assert Path(second["path"]) == tmp_path / "Brand.v2.pretty" / "Logo.kicad_mod"


@pytest.mark.parametrize(
    "invert, expected",
    [(False, [255, 255, 0, 255, 0, 0]), (True, [0, 0, 0, 0, 255, 255])],
)
def test_16_bit_grayscale_threshold_and_transparency(tmp_path, invert, expected):
    # Pillow versions disagree on which mode can write 16-bit PNG transparency.
    # Row 1 is [0, 16448, 16449, 32767, 32768, 65535], row 2 its reverse.
    # Only 16449 is transparent, even though 16448 shares its high byte.
    path = tmp_path / "gray.png"
    path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAYAAAACEAAAAAAOpi7BAAAAAnRSTlNAQYcx8zsAAAAj"
            "SURBVHicY2RgcHBgYLTfx8hY/5/x//9Gxv//Dzox/D9wAABpHAsBPce22wAAAABJRU5E"
            "rkJggg=="
        )
    )
    mask = image_import._mask(str(path), 128, invert)
    assert mask.tobytes() == bytes(expected + expected[::-1])


def test_back_silk_is_readable_from_the_back(tmp_path):
    path = _image(tmp_path, ["#..", "#..", "###"])
    result = create_footprint_from_image(path, str(tmp_path / "Art"), "L", 3, layer="B.SilkS")
    [poly] = _polygons(result["path"], "B.SilkS")
    assert _contains(poly, 1, -1)
    assert not _contains(poly, -1, -1)


def test_long_staircase_is_simplified(tmp_path):
    rows = ["." * i + "##" + "." * (299 - i) for i in range(300)]
    result = create_footprint_from_image(_image(tmp_path, rows), str(tmp_path / "Art"), "Line", 301)
    [poly] = _polygons(result["path"])
    assert len(poly) <= 8
    for i in range(300):
        assert _contains(poly, i - 150, i - 149.5)
        assert not _contains(poly, i - 151, i - 149.5)


def test_blank_and_unsupported_images_leave_no_library(tmp_path):
    args = (_image(tmp_path, ["..."]), str(tmp_path / "Art"), "Logo", 5)
    with pytest.raises(ValueError, match="foreground"):
        create_footprint_from_image(*args)
    Image.new("L", (4, 4)).save(args[0], format="BMP")
    with pytest.raises(ValueError, match="Only PNG and JPEG"):
        create_footprint_from_image(*args)
    assert not (tmp_path / "Art.pretty").exists()


@pytest.mark.parametrize(
    "invalid",
    [
        {"width": 0},
        {"width": float("nan")},
        {"threshold": 256},
        {"threshold": 1.5},
        {"invert": "false"},
        {"overwrite": "true"},
        {"layer": "F.Cu"},
        {"name": "../escape"},
        {"name": r"..\escape"},
        {"name": 'quote"'},
        {"library_path": ""},
    ],
)
def test_rejects_invalid_parameters_before_writing(tmp_path, invalid):
    args = dict(
        image_path=_image(tmp_path, ["#"]), library_path=str(tmp_path / "Art"), name="Logo", width=5
    )
    with pytest.raises(ValueError):
        create_footprint_from_image(**{**args, **invalid})
    assert not list(tmp_path.rglob("*.kicad_mod"))


def test_limits_before_writing(tmp_path, monkeypatch):
    args = (_image(tmp_path, ["#.#", "###"]), str(tmp_path / "Art"), "Logo", 5)
    monkeypatch.setattr(image_import, "_MAX_RUNS", 2)
    with pytest.raises(ValueError, match="complex"):
        create_footprint_from_image(*args)
    monkeypatch.setattr(image_import, "_MAX_PIXELS", 5)
    with pytest.raises(ValueError, match="megapixels"):
        create_footprint_from_image(*args)
    assert not (tmp_path / "Art.pretty").exists()


@pytest.mark.integration
@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="requires kicad-cli")
@pytest.mark.parametrize(
    "layer, rows",
    [
        ("F.SilkS", ["#####", "#...#", "#.#.#", "#...#", "#####"]),
        ("B.SilkS", ["#...#", "#....", "###.."]),
    ],
)
def test_kicad_round_trip_and_svg(tmp_path, layer, rows):
    from cairosvg import svg2png

    library = tmp_path / "Art.pretty"
    create_footprint_from_image(_image(tmp_path, rows), str(library), "Logo", 10, layer=layer)
    # Inspect KiCad's own serialization independently of the writer.
    upgraded = tmp_path / "Upgraded.pretty"
    subprocess.run(
        ["kicad-cli", "fp", "upgrade", "--force", "-o", str(upgraded), str(library)],
        check=True,
        timeout=30,
    )
    path = upgraded / "Logo.kicad_mod"
    footprint = _footprint(path.read_text(encoding="utf-8"))
    attrs = next(item for item in footprint[2:] if str(item[0]) == "attr")
    assert {"board_only", "exclude_from_bom", "exclude_from_pos_files"} <= set(map(str, attrs))
    xs, ys = zip(*(point for poly in _polygons(path, layer) for point in poly))
    assert (min(xs), max(xs)) == (-5, 5)
    assert (min(ys), max(ys)) == (-len(rows), len(rows))

    subprocess.run(
        [
            "kicad-cli",
            "fp",
            "export",
            "svg",
            "--layers",
            layer,
            "--black-and-white",
            "-o",
            str(tmp_path),
            str(library),
        ],
        check=True,
        timeout=30,
    )
    png = svg2png(url=str(tmp_path / "Logo.svg"), output_width=100, output_height=20 * len(rows))
    assert png
    rgba = Image.open(io.BytesIO(png)).convert("RGBA")
    image = Image.new("L", rgba.size, 255)
    image.paste(rgba.convert("L"), mask=rgba.getchannel("A"))
    for y, row in enumerate(rows):
        if layer == "B.SilkS":
            row = row[::-1]
        for x, pixel in enumerate(row):
            assert (image.getpixel((x * 20 + 10, y * 20 + 10)) < 128) == (pixel == "#")


# --- follow-ups from the #678 review -----------------------------------------

# Hand-written in the shape KiCad 10.99's `kicad-cli fp upgrade` writes (a
# kicad_footprint_lib container around the footprint), as the #678 review
# describes it. No KiCad 10.99 was run to produce this sample.
KICAD_1099_UPGRADED = """(kicad_footprint_lib
  (version 20261031)
  (generator "pcbnew")
  (footprint "Logo"
    (version 20261031)
    (generator "pcbnew")
    (layer "F.Cu")
    (attr board_only exclude_from_pos_files exclude_from_bom)
    (fp_poly
      (pts (xy -5 -1) (xy -5 1) (xy 5 1) (xy 5 -1))
      (stroke (width 0) (type solid))
      (fill yes)
      (layer "F.SilkS")
    )
  )
)
"""


def test_footprint_node_found_inside_kicad_1099_library_container(tmp_path):
    footprint = _footprint(KICAD_1099_UPGRADED)
    assert str(footprint[1]) == "Logo"
    attrs = next(item for item in footprint[2:] if str(item[0]) == "attr")
    assert {"board_only", "exclude_from_bom", "exclude_from_pos_files"} <= set(map(str, attrs))
    path = tmp_path / "Logo.kicad_mod"
    path.write_text(KICAD_1099_UPGRADED, encoding="utf-8")
    assert _polygons(path) == [[(-5, -1), (-5, 1), (5, 1), (5, -1)]]


@pytest.mark.parametrize("fmt, suffix", [("BMP", ".bmp"), ("GIF", ".gif"), (None, ".py")])
def test_unsupported_format_names_png_and_jpeg(tmp_path, fmt, suffix):
    source = tmp_path / f"logo{suffix}"
    if fmt:
        Image.new("L", (4, 4), 0).save(source, format=fmt)
    else:
        source.write_text("print('not an image')\n", encoding="utf-8")
    library = tmp_path / "Art.pretty"
    with pytest.raises(ValueError, match="Only PNG and JPEG images are supported"):
        create_footprint_from_image(str(source), str(library), "Logo", 5)
    assert not library.exists()


def test_result_reports_pixel_size_without_warning_when_coarse(tmp_path):
    result = create_footprint_from_image(_image(tmp_path, ["##"]), str(tmp_path / "A"), "L", 5)
    assert result["pixelSizeMm"] == 2.5
    assert "warning" not in result


def test_result_warns_when_pixels_are_finer_than_silkscreen(tmp_path):
    # 200 px across 10 mm: 0.05 mm per pixel, under the ~0.1 mm fab minimum.
    result = create_footprint_from_image(
        _image(tmp_path, ["#" * 200]), str(tmp_path / "A"), "L", 10
    )
    assert result["pixelSizeMm"] == 0.05
    assert "0.1 mm" in result["warning"]
    assert "0.05" in result["warning"]
