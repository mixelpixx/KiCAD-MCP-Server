"""DC resistance of a net's copper between two electrodes: a 2-D finite-difference solve.

The copper of one net is rasterised, layer by layer, on a square grid (a cell
is copper when its centre lies inside a copper polygon). Neighbouring copper
cells on one layer conduct with the sheet conductance of that layer,
``t / rho``, which is exact for square cells. Plated barrels (vias, plated
through-hole pads) join the cell under their centre on each copper layer they
reach to the same cell on the next copper layer down, with the conductance of
a plated tube, ``pi * d * t_plate / (rho * gap)``, where *gap* is the
dielectric between the two layers. The two electrodes (pads) are held at
1 V and 0 V, the Laplace equation is solved with SciPy's sparse solvers, and
``R = 1 V / I``.

Pours, neck-downs, thermal spokes, slots in a plane and the number of vias are
all in the result, which a sum of ``L / W`` over the tracks misses.

Limits:

- DC at 20 C (rho = 1.72e-8 ohm m); no skin effect, no temperature rise.
- Copper thickness is uniform per layer (what the stack-up says, before
  plating of outer layers unless overridden).
- Geometry is resolved to one cell: features narrower than the cell are
  lost or widened, a pad electrode is the set of cells whose centre lies in
  the pad, and a barrel touches one cell per layer (the spreading resistance
  right at a via is underestimated by about a cell's worth).
- Electrodes are equipotential, as a soldered lead would make them.

The module has no pcbnew dependency so it can be tested on synthetic shapes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

RHO_CU = 1.72e-8  # ohm m, copper at 20 C
PLATING_M = 25e-6  # m, typical via barrel plating (IPC-6012 class 2 average 20-25 um)
DEFAULT_CELL_MM = 0.1
# Copper cells (unknowns) the solver accepts. A sparse LU of a 2-D grid with
# minimum-degree ordering takes about 2 s for 160 000 cells and 10-15 s for
# 640 000 on a desktop CPU; time and memory grow faster than linearly.
DEFAULT_MAX_CELLS = 1_500_000
# Grid cells (all layers, copper or not) allocated for the rasteriser.
_MAX_GRID_CELLS = 40_000_000
# Chunk of rows x edges evaluated at once by the rasteriser.
_RASTER_CHUNK = 2_000_000

Point = Tuple[float, float]
Ring = Sequence[Point]
# A polygon is its outline followed by its holes, filled by the even-odd rule.
Polygon = Sequence[Ring]


class CopperModelError(ValueError):
    """Bad input or a model that cannot be built; the message is for the caller."""


@dataclass
class Barrel:
    """A plated hole at (x, y) mm joining copper layers ``top`` to ``bottom``
    (indices into the layer list, inclusive; ``None`` is the last layer)."""

    x: float
    y: float
    drill_mm: float
    top: int = 0
    bottom: Optional[int] = None


@dataclass
class Grid:
    x0: float
    y0: float
    nx: int
    ny: int
    cell: float

    def cell_of(self, x: float, y: float) -> Optional[Tuple[int, int]]:
        c = int(math.floor((x - self.x0) / self.cell))
        r = int(math.floor((y - self.y0) / self.cell))
        if 0 <= r < self.ny and 0 <= c < self.nx:
            return r, c
        return None


def _polygon_edges(polygon: Polygon) -> Optional[np.ndarray]:
    """``(E, 4)`` array of x1, y1, x2, y2 for every edge of every ring (closed)."""
    chunks = []
    for ring in polygon:
        pts = np.asarray(ring, dtype=float)
        if pts.ndim != 2 or len(pts) < 3:
            continue
        nxt = np.roll(pts, -1, axis=0)
        chunks.append(np.column_stack([pts, nxt]))
    if not chunks:
        return None
    return np.vstack(chunks)


def rasterise(polygons: Iterable[Polygon], grid: Grid) -> np.ndarray:
    """Boolean ``(ny, nx)`` mask of the cells whose centre is inside any polygon.

    Each polygon is filled by the even-odd rule over its outline and holes
    (fractured KiCad zone fills, with zero-width slits, fill the same way);
    polygons are OR-ed together. Scan-line with half-open crossings, so a
    cell centre on a shared edge belongs to exactly one side.
    """
    mask = np.zeros((grid.ny, grid.nx), dtype=bool)
    for polygon in polygons:
        edges = _polygon_edges(polygon)
        if edges is None:
            continue
        x1, y1, x2, y2 = edges.T
        horizontal = y1 == y2
        if horizontal.all():
            continue
        x1, y1, x2, y2 = x1[~horizontal], y1[~horizontal], x2[~horizontal], y2[~horizontal]
        ymin, ymax = min(y1.min(), y2.min()), max(y1.max(), y2.max())
        r0 = max(0, int(math.ceil((ymin - grid.y0) / grid.cell - 0.5)))
        r1 = min(grid.ny - 1, int(math.floor((ymax - grid.y0) / grid.cell - 0.5)))
        if r1 < r0:
            continue
        lo_y = np.minimum(y1, y2)
        hi_y = np.maximum(y1, y2)
        slope = (x2 - x1) / (y2 - y1)
        step = max(1, _RASTER_CHUNK // max(1, len(x1)))
        for start in range(r0, r1 + 1, step):
            rows = np.arange(start, min(r1 + 1, start + step))
            yc = grid.y0 + (rows + 0.5) * grid.cell
            ys = yc[:, None]
            crosses = (lo_y[None, :] <= ys) & (ys < hi_y[None, :])
            xs = np.where(crosses, x1[None, :] + (ys - y1[None, :]) * slope[None, :], np.inf)
            xs.sort(axis=1)
            count = crosses.sum(axis=1)
            width = int(count.max()) if len(count) else 0
            if width < 2:
                continue
            xs = xs[:, : width - (width % 2)]
            a = xs[:, 0::2]
            b = xs[:, 1::2]
            valid = np.isfinite(a) & np.isfinite(b)
            # cell c is in [a, b) when a <= x0 + (c + 0.5) cell < b
            c_lo = np.ceil((a - grid.x0) / grid.cell - 0.5)
            c_hi = np.ceil((b - grid.x0) / grid.cell - 0.5)  # exclusive
            c_lo = np.clip(np.where(valid, c_lo, 0), 0, grid.nx).astype(int)
            c_hi = np.clip(np.where(valid, c_hi, 0), 0, grid.nx).astype(int)
            diff = np.zeros((len(rows), grid.nx + 1), dtype=np.int32)
            ri = np.broadcast_to(np.arange(len(rows))[:, None], c_lo.shape)
            keep = c_hi > c_lo
            np.add.at(diff, (ri[keep], c_lo[keep]), 1)
            np.add.at(diff, (ri[keep], c_hi[keep]), -1)
            filled = np.cumsum(diff[:, :-1], axis=1) > 0
            mask[rows] |= filled
    return mask


def _bounds(polygons: Iterable[Polygon]) -> Optional[Tuple[float, float, float, float]]:
    box: Optional[List[float]] = None
    for polygon in polygons:
        for ring in polygon:
            pts = np.asarray(ring, dtype=float)
            if pts.ndim != 2 or len(pts) == 0:
                continue
            lo = pts.min(axis=0)
            hi = pts.max(axis=0)
            if box is None:
                box = [lo[0], lo[1], hi[0], hi[1]]
            else:
                box = [
                    min(box[0], lo[0]),
                    min(box[1], lo[1]),
                    max(box[2], hi[0]),
                    max(box[3], hi[1]),
                ]
    return None if box is None else (box[0], box[1], box[2], box[3])


class CopperModel:
    """The copper of one net on every layer, ready to solve between electrodes.

    *layers*: layer names top to bottom. *thickness_m*: copper thickness per
    layer (m). *gaps_m*: dielectric thickness between consecutive layers (m),
    one fewer than layers. *shapes*: ``{layer: [polygon, ...]}`` in mm.
    """

    def __init__(
        self,
        layers: Sequence[str],
        thickness_m: Sequence[float],
        gaps_m: Sequence[float],
        shapes: Dict[str, List[Polygon]],
        barrels: Sequence[Barrel] = (),
        cell_mm: float = DEFAULT_CELL_MM,
        plating_m: float = PLATING_M,
        rho: float = RHO_CU,
        max_cells: int = DEFAULT_MAX_CELLS,
    ) -> None:
        if not layers:
            raise CopperModelError("no copper layers")
        if len(thickness_m) != len(layers) or len(gaps_m) != len(layers) - 1:
            raise CopperModelError("need one thickness per layer and one gap between layers")
        if not cell_mm or cell_mm <= 0:
            raise CopperModelError(f"cell size must be positive, got {cell_mm}")
        self.layers = list(layers)
        self.thickness = [float(t) for t in thickness_m]
        self.gaps = [float(g) for g in gaps_m]
        self.rho = rho
        self.plating = plating_m
        self.barrels = list(barrels)
        all_polys = [p for name in self.layers for p in shapes.get(name, [])]
        box = _bounds(all_polys)
        if box is None:
            raise CopperModelError("the net has no copper")
        cell = float(cell_mm)
        x0 = math.floor(box[0] / cell) * cell - cell
        y0 = math.floor(box[1] / cell) * cell - cell
        nx = int(math.ceil((box[2] - x0) / cell)) + 2
        ny = int(math.ceil((box[3] - y0) / cell)) + 2
        if nx * ny * len(self.layers) > _MAX_GRID_CELLS:
            raise CopperModelError(
                f"a {nx} x {ny} grid on {len(self.layers)} layers is too large; "
                "use a larger cell size"
            )
        self.grid = Grid(x0, y0, nx, ny, cell)
        self.masks = np.stack([rasterise(shapes.get(name, []), self.grid) for name in self.layers])
        self.n = int(self.masks.sum())
        if self.n > max_cells:
            raise CopperModelError(
                f"the net has {self.n} copper cells at {cell:g} mm, more than {max_cells}; "
                "use a larger cell size"
            )
        self.index = -np.ones(self.masks.shape, dtype=np.int64)
        self.index[self.masks] = np.arange(self.n)
        self._G: Any = None
        self._labels: Optional[np.ndarray] = None
        self.barrel_links = 0

    # -- assembly ------------------------------------------------------------ #

    def _assemble(self) -> None:
        import scipy.sparse as sp
        from scipy.sparse.csgraph import connected_components

        rows: List[np.ndarray] = []
        cols: List[np.ndarray] = []
        vals: List[np.ndarray] = []
        for li in range(len(self.layers)):
            sheet = self.thickness[li] / self.rho
            idx = self.index[li]
            for a, b in ((idx[:, :-1], idx[:, 1:]), (idx[:-1, :], idx[1:, :])):
                both = (a >= 0) & (b >= 0)
                i, j = a[both], b[both]
                rows.append(i)
                cols.append(j)
                vals.append(np.full(len(i), sheet))
        links_i, links_j, links_g = [], [], []
        for barrel in self.barrels:
            cell = self.grid.cell_of(barrel.x, barrel.y)
            if cell is None or barrel.drill_mm <= 0:
                continue
            r, c = cell
            last = len(self.layers) - 1 if barrel.bottom is None else barrel.bottom
            present = [li for li in range(barrel.top, last + 1) if self.index[li, r, c] >= 0]
            for upper, lower in zip(present, present[1:]):
                gap = sum(self.gaps[upper:lower])
                if gap <= 0:
                    continue
                area = math.pi * barrel.drill_mm * 1e-3 * self.plating
                links_i.append(self.index[upper, r, c])
                links_j.append(self.index[lower, r, c])
                links_g.append(area / (self.rho * gap))
        self.barrel_links = len(links_i)
        if links_i:
            rows.append(np.asarray(links_i, dtype=np.int64))
            cols.append(np.asarray(links_j, dtype=np.int64))
            vals.append(np.asarray(links_g, dtype=float))
        i = np.concatenate(rows) if rows else np.zeros(0, dtype=np.int64)
        j = np.concatenate(cols) if cols else np.zeros(0, dtype=np.int64)
        g = np.concatenate(vals) if vals else np.zeros(0)
        off = sp.coo_matrix((g, (i, j)), shape=(self.n, self.n)).tocsr()
        off = off + off.T
        degree = np.asarray(off.sum(axis=1)).ravel()
        self._G = (sp.diags(degree) - off).tocsr()
        _, self._labels = connected_components(off, directed=False)

    # -- electrodes ------------------------------------------------------------ #

    def electrode(
        self, parts: Sequence[Tuple[str, Polygon]], centre: Optional[Point] = None
    ) -> np.ndarray:
        """Unknown indices of the copper cells under a pad.

        *parts*: ``[(layer, polygon), ...]``. When no cell centre falls inside
        the pad (a pad smaller than a cell), the cell under *centre* on each of
        the pad's layers is used, if it is copper.
        """
        cells: List[int] = []
        layers_seen: List[int] = []
        for layer, polygon in parts:
            if layer not in self.layers:
                continue
            li = self.layers.index(layer)
            layers_seen.append(li)
            mask = rasterise([polygon], self.grid) & self.masks[li]
            cells.extend(self.index[li][mask].tolist())
        if not cells and centre is not None:
            cell = self.grid.cell_of(*centre)
            if cell is not None:
                for li in layers_seen:
                    k = self.index[li, cell[0], cell[1]]
                    if k >= 0:
                        cells.append(int(k))
        return np.unique(np.asarray(cells, dtype=np.int64))

    # -- solve ------------------------------------------------------------------ #

    def resistance(self, a: np.ndarray, b: np.ndarray) -> Dict[str, Any]:
        """Solve with *a* at 1 V and *b* at 0 V.

        Returns ``{resistance (ohm, inf when not connected), connected,
        cells (in the conducting copper), layersUsed}``.
        """
        if len(a) == 0 or len(b) == 0:
            raise CopperModelError("an electrode has no copper cells")
        if np.intersect1d(a, b).size:
            raise CopperModelError("the two electrodes share copper cells")
        if self._G is None:
            self._assemble()
        labels = self._labels
        assert labels is not None
        shared = np.intersect1d(labels[a], labels[b])
        if shared.size == 0:
            return {"resistance": math.inf, "connected": False, "cells": 0, "layersUsed": []}
        keep = np.isin(labels, shared)
        fixed = np.zeros(self.n, dtype=bool)
        fixed[a] = True
        fixed[b] = True
        v = np.zeros(self.n)
        v[a] = 1.0
        free = keep & ~fixed
        free_idx = np.nonzero(free)[0]
        G = self._G
        if free_idx.size:
            fixed_idx = np.nonzero(fixed)[0]
            Gff = G[free_idx][:, free_idx]
            rhs = -(G[free_idx][:, fixed_idx] @ v[fixed_idx])
            v[free_idx] = _solve(Gff, rhs)
        current = float((G[a] @ v).sum())
        resistance = math.inf if current <= 0 else 1.0 / current
        used = sorted(
            {
                self.layers[li]
                for li in range(len(self.layers))
                if keep[self.index[li][self.masks[li]]].any()
            },
            key=self.layers.index,
        )
        return {
            "resistance": resistance,
            "connected": True,
            "cells": int(keep.sum()),
            "layersUsed": used,
        }


def _solve(A: Any, rhs: np.ndarray) -> np.ndarray:
    """Sparse LU with minimum-degree ordering on A + A^T (A is symmetric).

    About twice as fast as the default COLAMD ordering on grid Laplacians, and
    far faster than conjugate gradients with a Jacobi preconditioner, whose
    iteration count grows with the square of the grid size.
    """
    import scipy.sparse.linalg as spla

    return np.asarray(spla.splu(A.tocsc(), permc_spec="MMD_AT_PLUS_A").solve(rhs))
