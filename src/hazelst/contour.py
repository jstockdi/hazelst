"""Closed contours of a small regular grid (the outlook's jet line). Pure.

The grid is interpolated with Catmull-Rom splines, then traced with marching squares.
Coordinates are grid units: x along a row, y down the rows.
"""

from __future__ import annotations

from collections.abc import Sequence

Grid = Sequence[Sequence[float]]
Point = tuple[float, float]
# An edge between two neighboring fine-grid nodes, named by its lower node and direction.
_Edge = tuple[int, int, str]


def _spline(a: float, b: float, c: float, d: float, t: float) -> float:
    """The Catmull-Rom curve through b (t=0) and c (t=1)."""
    return b + 0.5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - d + t * (3 * (b - c) + d - a)))


def sample(grid: Grid, x: float, y: float) -> float:
    """The interpolated value at (x, y); outside the grid, its nearest edge's."""
    rows, columns = len(grid), len(grid[0])
    x, y = min(max(x, 0.0), columns - 1.0), min(max(y, 0.0), rows - 1.0)
    i, j = min(int(x), columns - 2), min(int(y), rows - 2)

    def node(row: int, column: int) -> float:
        return grid[min(max(row, 0), rows - 1)][min(max(column, 0), columns - 1)]

    def across(row: int) -> float:
        return _spline(node(row, i - 1), node(row, i), node(row, i + 1), node(row, i + 2), x - i)

    return _spline(across(j - 1), across(j), across(j + 1), across(j + 2), y - j)


def _corners(ring: list[Point]) -> list[Point]:
    """The ring without repeated points and the points on a straight run (the stretches
    along the grid's edge)."""
    points = [(round(x, 4), round(y, 4)) for x, y in ring]
    points = [p for before, p in zip(points[-1:] + points[:-1], points, strict=True) if p != before]
    around = zip(points[-1:] + points[:-1], points, points[1:] + points[:1], strict=True)
    return [
        (x, y)
        for (x0, y0), (x, y), (x1, y1) in around
        if abs((x - x0) * (y1 - y) - (y - y0) * (x1 - x)) > 1e-6
    ]


def rings(grid: Grid, level: float, steps: int) -> list[list[Point]]:
    """The closed rings around the area at or above `level`, traced at `steps` points per
    grid cell. The area is closed along the grid's edge, so a ring there runs just
    outside it. Holes are rings too: fill with the even-odd rule."""
    width, height = (len(grid[0]) - 1) * steps + 1, (len(grid) - 1) * steps + 1
    # One ring of nodes around the grid, far below the level, closes every contour.
    values = [
        [
            sample(grid, i / steps, j / steps) - level
            if 0 <= i < width and 0 <= j < height
            else -1e9
            for i in range(-1, width + 1)
        ]
        for j in range(-1, height + 1)
    ]
    links: dict[_Edge, list[_Edge]] = {}

    def link(a: _Edge, b: _Edge) -> None:
        links.setdefault(a, []).append(b)
        links.setdefault(b, []).append(a)

    for j in range(height + 1):
        for i in range(width + 1):
            nw, ne = values[j][i] >= 0, values[j][i + 1] >= 0
            sw, se = values[j + 1][i] >= 0, values[j + 1][i + 1] >= 0
            top, bottom = (i, j, "h"), (i, j + 1, "h")
            left, right = (i, j, "v"), (i + 1, j, "v")
            crossed = [
                edge
                for edge, a, b in ((top, nw, ne), (right, ne, se), (bottom, sw, se), (left, nw, sw))
                if a != b
            ]
            if len(crossed) == 2:
                link(crossed[0], crossed[1])
            elif len(crossed) == 4:  # a saddle: keep the two high corners apart
                if nw:
                    link(left, top)
                    link(right, bottom)
                else:
                    link(top, right)
                    link(bottom, left)

    def point(edge: _Edge) -> Point:
        i, j, kind = edge
        a, b = values[j][i], values[j][i + 1] if kind == "h" else values[j + 1][i]
        t = a / (a - b)
        x, y = (i + t, j) if kind == "h" else (i, j + t)
        return (x - 1) / steps, (y - 1) / steps

    out: list[list[Point]] = []
    left_to_visit = set(links)
    for start in links:
        if start not in left_to_visit:
            continue
        ring = [start]
        left_to_visit.discard(start)
        while (after := next((e for e in links[ring[-1]] if e in left_to_visit), None)) is not None:
            ring.append(after)
            left_to_visit.discard(after)
        out.append(_corners([point(e) for e in ring]))
    return out
