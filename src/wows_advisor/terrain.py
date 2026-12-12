"""Terrain measurements from a map's land mask (the minimap's alpha channel).

The minimap covers the playable area, north up. It is split into a 3x3 grid of compass
regions. For each region: how much is land, how much water is near an island (cover to hide
or ambush behind), and how much water is open sea far from any island.
"""

from __future__ import annotations

REGIONS = [["NW", "N", "NE"], ["W", "C", "E"], ["SW", "S", "SE"]]
REGION_NAMES = {
    "NW": "north-west", "N": "north", "NE": "north-east",
    "W": "west", "C": "center", "E": "east",
    "SW": "south-west", "S": "south", "SE": "south-east",
}
COVER_KM = 2.0  # water this close to an island counts as covered
OPEN_KM = 5.0  # water this far from any island is open sea
CELL_PX = 4  # downsample the 760 px mask to ~190 cells before the distance pass


def _grid(width: int, height: int, alpha: bytes | bytearray, cell: int) -> tuple[int, int, list[bool]]:
    gw, gh = width // cell, height // cell
    land = [False] * (gw * gh)
    for gy in range(gh):
        for gx in range(gw):
            hit = 0
            for y in range(gy * cell, gy * cell + cell):
                row = y * width + gx * cell
                hit += sum(1 for v in alpha[row:row + cell] if v > 128)
            land[gy * gw + gx] = hit * 2 >= cell * cell
    return gw, gh, land


def _distance(gw: int, gh: int, land: list[bool]) -> list[float]:
    """Distance from each cell to the nearest land cell, in cells (two-pass chamfer)."""
    inf = float(gw + gh) * 2
    d = [0.0 if v else inf for v in land]
    a, b = 1.0, 1.4142
    for y in range(gh):
        for x in range(gw):
            i = y * gw + x
            if d[i] == 0:
                continue
            best = d[i]
            if x > 0: best = min(best, d[i - 1] + a)
            if y > 0:
                best = min(best, d[i - gw] + a)
                if x > 0: best = min(best, d[i - gw - 1] + b)
                if x < gw - 1: best = min(best, d[i - gw + 1] + b)
            d[i] = best
    for y in range(gh - 1, -1, -1):
        for x in range(gw - 1, -1, -1):
            i = y * gw + x
            if d[i] == 0:
                continue
            best = d[i]
            if x < gw - 1: best = min(best, d[i + 1] + a)
            if y < gh - 1:
                best = min(best, d[i + gw] + a)
                if x < gw - 1: best = min(best, d[i + gw + 1] + b)
                if x > 0: best = min(best, d[i + gw - 1] + b)
            d[i] = best
    return d


def measure(width: int, height: int, alpha: bytes | bytearray, size_km: float) -> dict:
    """Land, cover and open-sea percentages for the whole map and each compass region."""
    gw, gh, land = _grid(width, height, alpha, CELL_PX)
    dist = _distance(gw, gh, land)
    km_per_cell = size_km / gw

    def stats(cells: list[int]) -> dict:
        water = [i for i in cells if not land[i]]
        n = len(cells) or 1
        nw = len(water) or 1
        far = max((dist[i] for i in water), default=0.0) * km_per_cell
        return {
            "land_pct": round(100 * (n - len(water)) / n, 1),
            "cover_pct": round(100 * sum(1 for i in water if dist[i] * km_per_cell <= COVER_KM) / nw, 1),
            "open_pct": round(100 * sum(1 for i in water if dist[i] * km_per_cell > OPEN_KM) / nw, 1),
            "farthest_km": round(far, 1),
        }

    out = stats(list(range(gw * gh)))
    out["regions"] = {}
    for ry, row in enumerate(REGIONS):
        for rx, name in enumerate(row):
            x0, x1 = rx * gw // 3, (rx + 1) * gw // 3
            y0, y1 = ry * gh // 3, (ry + 1) * gh // 3
            cells = [y * gw + x for y in range(y0, y1) for x in range(x0, x1)]
            out["regions"][name] = stats(cells)
    return out
