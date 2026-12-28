"""Read live board material and zone fill geometry in nanometres."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from math import dist, hypot, isfinite, sqrt


def _xy(point):
    return point.x_nm, point.y_nm


def _side(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _crosses(a, b, p):
    # Half-open +X ray: count a shared vertex just once.
    return (a[1] > p[1]) != (b[1] > p[1]) and _side(a, b, p) * (b[1] - a[1]) > 0


@dataclass(frozen=True)
class _Line:
    a: tuple
    b: tuple

    def distance(self, p):
        x, y = self.a
        dx, dy = self.b[0] - x, self.b[1] - y
        u = ((p[0] - x) * dx + (p[1] - y) * dy) / (dx * dx + dy * dy)
        if 0 <= u <= 1:
            return abs(_side(self.a, self.b, p)) / hypot(dx, dy)
        return min(hypot(p[0] - i, p[1] - j) for i, j in (self.a, self.b))

    def crosses(self, p):
        return _crosses(self.a, self.b, p)

    def extrema(self):
        return self.a, self.b


@dataclass(frozen=True)
class _Arc:
    a: tuple
    b: tuple
    center: tuple
    radius: float

    def on_sweep(self, p):
        # Orient the chord so the defining midpoint lies on its positive side.
        return self.a == self.b or _side(self.a, self.b, p) >= 0

    def distance(self, p):
        length = dist(p, self.center)
        if length:
            x, y = self.center
            nearest = (x + (p[0] - x) * self.radius / length, y + (p[1] - y) * self.radius / length)
            if self.on_sweep(nearest):
                return abs(length - self.radius)
        return min(dist(p, self.a), dist(p, self.b))

    def crosses(self, p):
        # Replacing an arc by its chord toggles parity inside the circular
        # segment. Break chord ties towards +X then +Y as in the ray test.
        if self.a == self.b:
            return dist(p, self.center) < self.radius
        side = _side(self.a, self.b, p) or self.a[1] - self.b[1] or self.b[0] - self.a[0]
        return _crosses(self.a, self.b, p) ^ (side > 0 and dist(p, self.center) < self.radius)

    def extrema(self):
        yield self.a
        yield self.b
        x, y = self.center
        r = self.radius
        for point in ((x - r, y), (x + r, y), (x, y - r), (x, y + r)):
            if self.on_sweep(point):
                yield point


def _arc(a, m, b):
    # Circumcentre relative to a; keep determinant arithmetic integral.
    det = 2 * _side(a, m, b)
    if not det:
        raise ValueError("Degenerate Edge.Cuts arc")
    x, y = a
    u, v = m[0] - x, m[1] - y
    w, z = b[0] - x, b[1] - y
    h, k = u * u + v * v, w * w + z * z
    center = x + (h * z - k * v) / det, y + (k * u - h * w) / det
    if det > 0:
        a, b = b, a
    return _Arc(a, b, center, dist(center, a))


def _edges(shape):
    proto = shape.proto.shape
    kind = proto.WhichOneof("geometry")
    fields = {
        "rectangle": ("top_left", "bottom_right"),
        "circle": ("center", "radius_point"),
        "arc": ("start", "mid", "end"),
        "segment": ("start", "end"),
    }
    if kind not in fields:
        raise ValueError("Unsupported Edge.Cuts shape")
    geometry = getattr(proto, kind)
    if not all(geometry.HasField(name) for name in fields[kind]):
        raise ValueError("Missing Edge.Cuts point")
    points = [_xy(getattr(geometry, n)) for n in fields[kind]]
    if kind == "rectangle":
        (x, y), (u, v) = points
        x, u = sorted((x, u))
        y, v = sorted((y, v))
        r = geometry.corner_radius.value_nm
        if r:
            if r < 0 or 2 * r > min(u - x, v - y):
                raise ValueError("Invalid Edge.Cuts corner radius")
            # Orient each chord with the circular cap on its positive side.
            arcs = [
                _Arc((x + r, y), (x, y + r), (x + r, y + r), r),
                _Arc((u, y + r), (u - r, y), (u - r, y + r), r),
                _Arc((u - r, v), (u, v - r), (u - r, v - r), r),
                _Arc((x, v - r), (x + r, v), (x + r, v - r), r),
            ]
            for corner, following in zip(arcs, arcs[1:] + arcs[:1]):
                yield corner
                if corner.a != following.b:
                    yield _Line(corner.a, following.b)
            return
        corners = [(x, y), (u, y), (u, v), (x, v), (x, y)]
        for a, b in zip(corners, corners[1:]):
            yield _Line(a, b)
    elif kind == "circle":
        center, p = points
        yield _Arc(p, p, center, dist(center, p))
    elif kind == "arc":
        yield _arc(*points)
    else:
        yield _Line(*points)


def _intersects(first, second):
    """Reject overlap or contact anywhere except a shared endpoint."""
    shared = {first.a, first.b} & {second.a, second.b}
    if isinstance(second, _Line):
        first, second = second, first
    if isinstance(second, _Line):
        a, b = first.a, first.b
        c, d = second.a, second.b
        if len(shared) == 2:
            return True
        if shared:
            point = next(iter(shared))
            u, v = [p for p in (a, b, c, d) if p != point]
            return first.distance(v) == 0 or second.distance(u) == 0
        return _side(a, b, c) * _side(a, b, d) <= 0 and _side(c, d, a) * _side(c, d, b) <= 0

    # Find candidate intersections on the supporting circle. The common
    # chord of two circles is perpendicular to their line of centres.
    x, y = second.center
    r = second.radius
    if isinstance(first, _Line):
        a, b = first.a, first.b
        length = dist(a, b)
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        offset = _side(a, b, second.center) / length
        foot_x, foot_y = x + dy * offset, y - dx * offset
    else:
        length = dist(first.center, second.center)
        if not length:
            if first.radius != r:
                return False
            if first.a == first.b or second.a == second.b:
                return True
            return first == second or any(
                edge.on_sweep(p)
                for edge, other in ((first, second), (second, first))
                for p in (other.a, other.b)
                if p not in shared
            )
        dx, dy = (y - first.center[1]) / length, (first.center[0] - x) / length
        offset = (length**2 + r**2 - first.radius**2) / (2 * length)
        foot_x, foot_y = x + dy * offset, y - dx * offset
    if abs(offset) > r:
        return False
    half = sqrt(max(0, (r - offset) * (r + offset)))
    for t in (half, -half):
        p = foot_x + t * dx, foot_y + t * dy
        if any(dist(p, v) < 0.001 for v in shared) or not second.on_sweep(p):
            continue
        if isinstance(first, _Line):
            if first.distance(p) < 0.001:
                return True
        elif first.on_sweep(p):
            return True
    return False


def _bounds(edge):
    xs, ys = zip(*edge.extrema())
    return min(xs), min(ys), max(xs), max(ys)


def _close_gaps(edges):
    # Bridge only unique pairs of unmatched ends. Keep the original arc and
    # line geometry for clearance and parity rather than moving endpoints.
    degree = Counter(v for e in edges for v in (e.a, e.b))
    loose = [v for v, count in degree.items() if count == 1]
    for a in loose:
        matches = [b for b in loose if b != a and dist(a, b) <= 10_000]
        if len(matches) != 1:
            raise ValueError("Missing, open or ambiguous Edge.Cuts contour")
        if a < matches[0]:
            edges.append(_Line(a, matches[0]))


def outline(board, footprints, inset):
    """Return raw outline bounds and an even-odd test with edge clearance."""
    from kipy.board_types import BoardLayer

    shapes = list(board.get_shapes())
    for fp in footprints:
        shapes.extend(fp.definition.shapes)
    edges = [e for shape in shapes if shape.layer == BoardLayer.BL_Edge_Cuts for e in _edges(shape)]
    _close_gaps(edges)
    degree = Counter(v for e in edges for v in (e.a, e.b))
    if (
        not edges
        or any(e.a == e.b and (isinstance(e, _Line) or not e.radius) for e in edges)
        or any(d != 2 for d in degree.values())
    ):
        raise ValueError("Missing, open or invalid Edge.Cuts contour")
    if not isfinite(inset) or inset < 0:
        raise ValueError("Invalid Edge.Cuts inset")
    boxes = [_bounds(e) for e in edges]
    for (a, (x1, y1, x2, y2)), (b, (u1, v1, u2, v2)) in combinations(zip(edges, boxes), 2):
        if x1 <= u2 and u1 <= x2 and y1 <= v2 and v1 <= y2 and _intersects(a, b):
            raise ValueError("Intersecting Edge.Cuts contours")
    left, top, right, bottom = zip(*boxes)

    def inside(x, y):
        parity = False
        for edge in edges:
            distance = edge.distance((x, y))
            if distance < inset or distance == 0:
                return False
            parity ^= edge.crosses((x, y))
        return parity

    return (round(min(left)), round(min(top)), round(max(right)), round(max(bottom))), inside


def _ring(ring):
    if not ring.closed or len(ring.nodes) < 3 or any(not n.HasField("point") for n in ring.nodes):
        raise ValueError("Invalid or unsupported zone fill ring")
    points = [_xy(n.point) for n in ring.nodes]
    # Index by horizontal 1 mm strips. Real fills have thousands of vertices,
    # often with doubled bridges connecting cutouts to the outer contour.
    strips = defaultdict(list)
    area = 0
    segments = set()
    a = points[-1]
    for b in points:
        area += a[0] * b[1] - a[1] * b[0]
        if (b, a) in segments:
            segments.remove((b, a))
        elif (a, b) in segments:
            raise ValueError("Duplicate zone fill edge")
        elif a != b:
            segments.add((a, b))
        a = b
    for a, b in segments:
        low, high = sorted((a[1] // 1_000_000, b[1] // 1_000_000))
        for i in range(low, high + 1):
            strips[i].append((a, b))
    if not area:
        raise ValueError("Degenerate zone fill ring")

    def contains(x, y):
        parity = False
        for a, b in strips.get(y // 1_000_000, ()):
            if not min(a[1], b[1]) <= y <= max(a[1], b[1]):
                continue
            if min(a[0], b[0]) <= x <= max(a[0], b[0]) and not _side(a, b, (x, y)):
                return None  # exclude ambiguous boundaries, including hole rims
            parity ^= _crosses(a, b, (x, y))
        return parity

    return contains


def filled(board, net_name):
    """Union the net's recorded copper fill across all layers, never zone boxes."""
    from kipy.board_types import BoardLayer, ZoneType

    polygons = []
    for zone in board.get_zones():
        net = zone.net
        if net is None or net.name != net_name:
            continue
        layers = zone.proto.filled_polygons
        if (
            zone.type not in (ZoneType.ZT_COPPER, ZoneType.ZT_TEARDROP)
            or not zone.filled
            or not layers
            or {entry.layer for entry in layers} != set(zone.layers)
        ):
            raise ValueError(f"Missing or incomplete {net_name} zone fill; refill zones first")
        for layer in layers:
            if not BoardLayer.Name(layer.layer).endswith("_Cu") or not layer.shapes.polygons:
                raise ValueError(f"Unknown {net_name} copper fill")
            for poly in layer.shapes.polygons:
                polygons.append((_ring(poly.outline), [_ring(h) for h in poly.holes]))
    if not polygons:
        raise ValueError(f"No filled copper zones for {net_name}")

    def contains(x, y):
        return any(
            outer(x, y) and all(h(x, y) is False for h in holes) for outer, holes in polygons
        )

    return contains
