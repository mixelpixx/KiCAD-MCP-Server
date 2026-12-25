"""Trace a PNG or JPEG into filled silkscreen polygons in a KiCad footprint."""

import math
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

from commands.svg_import import Polygon, build_polygon
from PIL import Image, ImageOps, UnidentifiedImageError
from utils.file_io import write_text_atomic

# The original footprint writer's revision covers all primitives used here.
# KiCad 10.99 reads it directly. Writing this subset needs no runtime version probe.
_FOOTPRINT_VERSION = "20241229"

# Bound both decoded image memory and path complexity (e.g. a dithered photo).
_MAX_PIXELS = 16_000_000
_MAX_RUNS = 100_000

# Below this, one image pixel is finer than the minimum silkscreen line width
# most fabricators allow (about 0.1 to 0.15 mm), so thin strokes and gaps in
# the artwork can disappear or fill in at fab.
_MIN_PIXEL_MM = 0.1


def _mask(path: str, threshold: int, invert: bool) -> Image.Image:
    try:
        opened = Image.open(path, formats=("PNG", "JPEG"))
    except UnidentifiedImageError:
        raise ValueError(
            f"Only PNG and JPEG images are supported: {path}. Convert the image to PNG first."
        ) from None
    with opened as source:
        if source.width * source.height > _MAX_PIXELS:
            raise ValueError("Image exceeds 16 megapixels. Resize it before importing.")
        image = ImageOps.exif_transpose(source)

    ink = [255 if (value < threshold) != invert else 0 for value in range(256)]
    if image.mode in ("I", "I;16"):
        # Pillow clips 16-bit grayscale to 255 on RGBA conversion. Match the
        # transparent sample at full precision before using the high byte.
        transparent = image.info.get("transparency")
        table = [0 if v == transparent else ink[v >> 8] for v in range(65536)]
        mask = image.convert("I").point(table, "L")
    else:
        # Composite onto the background colour so transparent pixels stay blank
        # even for a white logo on transparent black with invert enabled.
        rgba = image.convert("RGBA")
        alpha = rgba.getchannel("A")
        gray = Image.new("L", rgba.size, 0 if invert else 255)
        gray.paste(rgba.convert("L"), mask=alpha)
        mask = gray.point(ink)
        mask.paste(0, mask=alpha.point(lambda a: 255 if a == 0 else 0))
    box = mask.getbbox()
    if not box:
        raise ValueError("No foreground pixels. Adjust threshold or invert the image.")
    return mask.crop(box)


def _simplify(points: Polygon) -> Polygon:
    """Douglas-Peucker with a quarter-pixel tolerance on a monotone edge."""
    # The closest mid-edge diagonal to a pixel centre is sqrt(2)/4 px away.
    # Stay below that distance to keep one-pixel strokes and gaps distinct.
    result = [points[0]]
    pending = [(0, len(points) - 1)]
    while pending:
        start, end = pending.pop()
        x, y = points[start]
        dx, dy = points[end][0] - x, points[end][1] - y
        farthest = 0.25 * math.hypot(dx, dy)
        split = None
        for i in range(start + 1, end):
            px, py = points[i]
            distance = abs(dx * (py - y) - dy * (px - x))
            if distance > farthest:
                split, farthest = i, distance
        if split is None:
            # A balanced split can introduce a redundant vertex on a straight edge.
            if len(result) >= 2:
                px, py = result[-2]
                if dx * (y - py) == dy * (x - px):
                    result.pop()
            result.append(points[end])
        else:
            # Repeated teeth can put the farthest point next to an endpoint
            # on every pass. Bound that quadratic case on long outlines.
            if end - start > 256 and min(split - start, end - split) < (end - start) / 4:
                split = (start + end) // 2
            pending.extend([(split, end), (start, split)])
    return result


def _extend(edge: Polygon, x: int, y: int) -> None:
    """Join run endpoints at pixel-edge midpoints, as in marching squares."""
    old_x = edge[-1][0]
    if x == old_x:
        return
    if edge[-1][1] != y - 0.5:
        edge.append((old_x, y - 0.5))
    if abs(x - old_x) > 1:
        half = 0.5 if x > old_x else -0.5
        edge.extend([(old_x + half, y), (x - half, y)])
    edge.append((x, y + 0.5))


def _trace(mask: Image.Image) -> Iterator[Polygon]:
    """Sweep rows, keeping a left and right outline for each foreground run.

    Only continue a polygon for a one-to-one overlap. At a split or merge
    close the old polygons and start new ones on the same horizontal seam.
    This leaves holes empty without needing a winding rule or a hole token
    in fp_poly. Runs touching only at a corner stay separate.
    """
    data = mask.tobytes()
    active: Dict[Tuple[int, int], Tuple[Polygon, Polygon]] = {}
    count = 0
    for y in range(mask.height + 1):  # empty final row closes the last outlines
        offset = y * mask.width
        row = data[offset : offset + mask.width]
        runs = []
        for match in re.finditer(b"\xff+", row):
            count += 1
            if count > _MAX_RUNS:
                raise ValueError("Image too complex. Resize it or reduce noise before importing.")
            runs.append(match.span())

        previous = list(active)
        current = {}
        j = 0
        for i, (left, right) in enumerate(runs):
            while j < len(previous) and previous[j][1] <= left:
                j += 1
            # The first possible predecessor must overlap this run, with
            # no second predecessor and no other successor on either side.
            if (
                j < len(previous)
                and previous[j][0] < right
                and (j + 1 == len(previous) or previous[j + 1][0] >= right)
                and (i == 0 or runs[i - 1][1] <= previous[j][0])
                and (i + 1 == len(runs) or runs[i + 1][0] >= previous[j][1])
            ):
                a, b = active.pop(previous[j])
                _extend(a, left, y)
                _extend(b, right, y)
            else:
                a, b = [(left, y)], [(right, y)]
            current[left, right] = a, b

        for (left, right), (a, b) in active.items():
            a.append((left, y))
            b.append((right, y))
            yield _simplify(a) + _simplify(b)[::-1]
        active = current


def create_footprint_from_image(
    image_path: str,
    library_path: str,
    name: str,
    width: float,
    threshold: int = 128,
    invert: bool = False,
    layer: str = "F.SilkS",
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Write a centred, graphics-only footprint. Dimensions refer to the visible artwork."""
    if (
        not isinstance(name, str)
        or not name.strip(" .")
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
    ):
        raise ValueError("name must be a footprint name without path or reserved characters.")
    if not isinstance(library_path, str) or not library_path.strip():
        raise ValueError("libraryPath is required.")
    if not isinstance(image_path, str) or not image_path.strip():
        raise ValueError("imagePath is required.")
    if type(width) not in (int, float) or not 0 < width <= 2000:
        raise ValueError("width must be positive and at most 2000 mm.")
    if type(threshold) is not int or not 0 <= threshold <= 255:
        raise ValueError("threshold must be an integer from 0 to 255.")
    if type(invert) is not bool or type(overwrite) is not bool:
        raise ValueError("invert and overwrite must be booleans.")
    if layer not in ("F.SilkS", "B.SilkS"):
        raise ValueError("layer must be F.SilkS or B.SilkS.")

    library = Path(library_path)
    if library.suffix.lower() != ".pretty":
        library = library.with_name(library.name + ".pretty")
    path = library / f"{name}.kicad_mod"
    if path.exists() and not overwrite:
        raise ValueError(f"Footprint already exists: {path}. Use overwrite=true to replace.")

    mask = _mask(image_path, threshold, invert)
    if layer == "B.SilkS":
        mask = ImageOps.mirror(mask)  # readable when viewed from the back
    scale = width / mask.width
    height = scale * mask.height
    # KiCad stores integer nanometres. Half-pixel steps must not collapse.
    if scale < 0.000002 or height > 2000:
        raise ValueError("Scaled artwork exceeds KiCad's coordinate range or resolution.")

    lines = [
        f'(footprint "{name}"',
        f"  (version {_FOOTPRINT_VERSION})",
        '  (generator "kicad-mcp")',
        '  (layer "F.Cu")',
        "  (attr board_only exclude_from_pos_files exclude_from_bom)",
        '  (property "Reference" "G***" (at 0 0) (layer "F.SilkS") (hide yes))',
        f'  (property "Value" "{name}" (at 0 0) (layer "F.Fab") (hide yes))',
    ]
    polygons = 0
    for outline in _trace(mask):
        points = [((x - mask.width / 2) * scale, (y - mask.height / 2) * scale) for x, y in outline]
        lines.append(build_polygon(points, layer, 0, True, footprint=True))
        polygons += 1
    lines.append(")")
    content = "\n".join(lines) + "\n"
    library.mkdir(parents=True, exist_ok=True)
    if overwrite:
        write_text_atomic(path, content, "\n")
    else:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    result: Dict[str, Any] = {
        "success": True,
        "path": str(path),
        "name": name,
        "width": width,
        "height": height,
        "layer": layer,
        "polygonCount": polygons,
        "pixelSizeMm": round(scale, 6),
    }
    if scale < _MIN_PIXEL_MM:
        result["warning"] = (
            f"Each image pixel is {scale:.3g} mm, below the ~{_MIN_PIXEL_MM} mm minimum "
            "silkscreen line width most fabs allow; thin strokes and gaps may vanish "
            "or fill in. Use a larger width or simpler artwork if that matters."
        )
    return result
