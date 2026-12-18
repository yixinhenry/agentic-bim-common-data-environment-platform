"""Recognise structural constraints from CAD primitives in drawing metres."""

import re
from collections import defaultdict

from shapely import MultiLineString, build_area
from shapely.geometry import Point, Polygon, box

_HINTS = {
    "columns": r"(?:^|[ _-])(?:COL(?:UMN)?S?|PILLAR)(?:$|[ _\d-])|柱(?!网)",
    "grid": r"(?:^|[ _-])(?:GRIDS?|AXES|AXIS)(?:$|[ _\d-])|轴线|柱网",
    "cores": r"(?:^|[ _-])(?:CORE|LIFTS?|ELEVATOR|STAIRS?)(?:$|[ _\d-])|核心筒|电梯|楼梯",
}


def category(name):
    return next((k for k, v in _HINTS.items() if re.search(v, name, re.I)), None)


class StructureScan:
    def __init__(self):
        self.edges = defaultdict(list)
        self.labels = []
        self.layers = set()

    def add(self, layer, pairs):
        kind = category(layer)
        if kind and pairs:
            self.layers.add(layer)
            self.edges[kind].extend((a, b) for a, b in pairs if a != b)

    def finish(self, walls, zones, sample=False):
        columns, cores = [], []
        for kind, output in (("columns", columns), ("cores", cores)):
            if not self.edges[kind]:
                continue
            area = build_area(MultiLineString(self.edges[kind]))
            for poly in getattr(area, "geoms", [area]):
                if not poly.is_empty and poly.area > 0.0025:
                    output.append(list(poly.bounds))
        grid = [[*a, *b] for a, b in self.edges["grid"]]
        lifts = [
            Point(x, y)
            for x, y, t in self.labels
            if re.fullmatch(r"L\d+|LIFT|ELEVATOR|电梯", t, re.I)
        ]
        stairs = [
            Point(x, y)
            for x, y, t in self.labels
            if re.fullmatch(r"ST-?\d+|STAIR[S]?|楼梯", t, re.I)
        ]
        banks = []
        for rings in walls:
            poly = Polygon(rings[0], rings[1:])
            envelope = poly.envelope
            if any(
                envelope.covers(box(*r))
                and poly.distance(box(*r)) < 0.6
                and any(box(*r).covers(p) for p in lifts)
                for r in cores
            ):
                banks.append(poly)
        # In HK18, the lift banks and stairs occupy the gap between opposing
        # residential wings. Estimate its perimeter from the nearest zone faces.
        demo = False
        if sample and len(banks) >= 2 and stairs:
            cx = sum(p.centroid.x for p in banks) / len(banks)
            cy = sum(p.centroid.y for p in banks) / len(banks)
            gaps = []
            for axis, centre in enumerate((cx, cy)):
                lo = max(r[axis + 2] for r in zones if r[axis + 2] < centre - 2)
                hi = min(r[axis] for r in zones if r[axis] > centre + 2)
                gaps.append((lo + 0.2, hi - 0.2))
            hub = box(gaps[0][0], gaps[1][0], gaps[0][1], gaps[1][1])
            if all(hub.covers(p) for p in [*stairs, *banks]):
                cores = [list(hub.bounds), *(r for r in cores if not hub.covers(box(*r)))]
                # This fixture has no structural discipline. Only propose a demo
                # column where the measured bank wall fully covers its footprint.
                if not columns and not grid:
                    for bank in banks:
                        l, b, r, t = bank.bounds
                        x = l + 0.10 if bank.centroid.x < cx else r - 0.10
                        for y in (b + 0.10, t - 0.10):
                            col = box(x - 0.1, y - 0.1, x + 0.1, y + 0.1)
                            if bank.buffer(1e-6).covers(col):
                                columns.append([round(v, 5) for v in col.bounds])
                    demo = bool(columns)
        # Derive grid lines only from aligned column centres, never from room labels.
        if not grid and columns:
            centres = [box(*r).centroid.coords[0] for r in columns]
            for i in (0, 1):
                groups = defaultdict(list)
                for p in centres:
                    groups[round(p[i], 3)].append(p[1 - i])
                for value, vs in groups.items():
                    if max(vs) - min(vs) > 0.2:
                        a, b = min(vs), max(vs)
                        grid.append([a, value, b, value] if i else [value, a, value, b])
        return {
            "cores": cores,
            "columns": columns,
            "grid": grid,
            "demo": demo,
            "lifts": len(banks),
            "stairs": len(stairs),
            "layers": sorted(self.layers),
        }
