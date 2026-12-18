"""Read-only construction preview. Geometry and all collision tests use metres."""

from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path

from shapely import STRtree, build_area, union_all
from shapely.geometry import LineString, MultiLineString, Polygon, box

from .cad_import.analysis import (
    _WALL_LAYER,
    _expanded_entities,
    _segments_from_entity,
    _unit_info,
    read_dxf,
)

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "HK18.dxf"
STOREY = 3.15
# Width, depth, corridor offset. Each worker proposes its own routing at the same datum.
SYSTEMS = {
    "Air": (0.38, 0.24, 0.0),
    "Water": (0.105, 0.105, -0.52),
    "Power": (0.26, 0.10, 0.52),
}
DATUM = 2.68


def segments(run):
    return zip(run["path"], run["path"][1:])


def run_profile(a, b, width):
    return LineString([a, b]).buffer(width / 2, cap_style="square")


def elevation_key(run):
    return run.get("circuit", run["system"])


def square_at(point, width):
    x, y = point
    h = width / 2
    return box(x - h, y - h, x + h, y + h)


def profiles(run):
    """Horizontal footprints for IFC, architectural clearance and MEP tests."""
    path, width = run["path"], run["width"]
    if len(path) == 1:
        yield square_at(path[0], width), "body"
    for a, b in segments(run):
        yield run_profile(a, b, width), "body"
    if run.get("join"):
        yield square_at(path[0], width), "offset"


def vertical_range(run, part, levels):
    if run.get("role") == "riser":
        return -0.18, run["depth"] - 0.18
    z = levels[elevation_key(run)]
    if part == "offset":
        base = levels[run["system"]]
        return min(z, base), max(z, base)
    return z - run["depth"] / 2, z + run["depth"] / 2


class Clearance:
    """Index the swept profiles once and test candidate elevations against real overlaps."""

    def __init__(self, runs):
        self.items = [(run, part, poly) for run in runs for poly, part in profiles(run)]
        self.contacts = []
        shapes = [it[2] for it in self.items]
        tree = STRtree(shapes)
        for i, shape in enumerate(shapes):
            for j in sorted(tree.query(shape)):
                if j >= i:
                    continue
                overlap = shape.intersection(shapes[j])
                if overlap.area > 1e-8:
                    self.contacts.append(
                        (i, int(j), [round(v, 3) for v in overlap.centroid.coords[0]])
                    )

    def contacts_at(self, levels):
        spans = [vertical_range(r, p, levels) for r, p, _ in self.items]
        for i, j, point in self.contacts:
            lo = max(spans[i][0], spans[j][0])
            hi = min(spans[i][1], spans[j][1])
            if hi - lo > 1e-7:
                yield i, j, [*point, round((lo + hi) / 2, 3)]

    def hits(self, levels):
        hits = {}
        for i, j, at in self.contacts_at(levels):
            a, b = self.items[i][0], self.items[j][0]
            if a["system"] == b["system"]:
                continue
            zone = a["wing"] if a["wing"] != "Core" else b["wing"]
            systems = [a["system"], b["system"]]
            hits[(*systems, *at)] = dict(systems=systems, at=at, zone=zone)
        return list(hits.values())


def intersections(runs, levels):
    return Clearance(runs).hits(levels)


def _guided_runs(system, waypoints, lane=None):
    """Route parallel services along a corridor picked on an unlabelled drawing."""
    width, depth, default = SYSTEMS[system]
    lane = default if lane is None else lane
    line = LineString(waypoints)
    if not line.is_simple or line.length < 1:
        raise ValueError("Draw a route at least 1 m long that does not cross itself.")
    path = line.offset_curve(lane, join_style="mitre") if lane else line
    if (
        path.geom_type != "LineString"
        or path.is_empty
        or path.length < 0.5 * line.length
    ):
        raise ValueError("Increase the spacing between bends.")
    return [
        dict(
            system=system,
            wing="Route",
            path=list(path.coords),
            target=None,
            width=width,
            depth=depth,
        )
    ]


def validate_request(scene, mode, picks):
    if mode not in ("arc", "mep") or scene.get("meshes"):
        raise ValueError("Select a CAD plan.")
    if not (scene["walls"] or scene["slab"]):
        raise ValueError("No wall or floor profiles found. Check CAD layers and units.")
    if mode == "mep" and not scene["automatic"]:
        left, bottom, right, top = scene["bounds"]
        if not isinstance(picks, list) or not 2 <= len(picks) <= 64:
            raise ValueError("Choose two or more route points on the plan.")
        for p in picks:
            if (
                not isinstance(p, list)
                or len(p) != 2
                or not all(isinstance(x, (float, int)) and math.isfinite(x) for x in p)
                or not (left <= p[0] <= right and bottom <= p[1] <= top)
            ):
                raise ValueError("Pick points within the drawing bounds.")
        _guided_runs("Air", picks)


def _profile(poly):
    def ring(r):
        return [[round(x, 5), round(y, 5)] for x, y in list(r.coords)[:-1]]

    return [ring(poly.exterior), *(ring(h) for h in poly.interiors)]


def _is_hk18(points, bounds):
    if any(abs(a - b) > 0.02 for a, b in zip(bounds, (-28, -23.6, 28, 23.6))):
        return False
    return all(
        k in points
        for k in (
            "WS1",
            "WS2",
            "EPS1",
            "EPS2",
            "VD1",
            "VD2",
            "VD3",
            "VD4",
            *(f"P{i:02}" for i in range(1, 19)),
            *(f"{w}{i:02}" for i, w in enumerate("NNNNEEEEESSSSWWWWW", 1)),
        )
    )


def read_scene(path: Path, name: str, analysis: dict | None = None) -> dict:
    """Extract the actual CAD linework, without the semantic candidate count limit."""
    from .layout_structure import StructureScan
    from .layout_structure import category as structure_kind

    structure = StructureScan()
    doc, _ = read_dxf(path)
    analysis = analysis or {}
    scale = analysis.get("unit_scale_to_metres") or _unit_info(doc, 0)[1]
    views = set(analysis.get("selected_plan_views", []))
    entities = [
        e
        for e in doc.modelspace()
        if not views or (e.dxftype() == "INSERT" and e.dxf.name in views)
    ]

    def xy(p):
        result = tuple(round(float(v) * scale, 5) for v in p[:2])
        if not all(math.isfinite(x) for x in result):
            raise ValueError("Invalid CAD coordinate")
        return result

    points = {}
    entry_widths = {}
    for ent in entities:
        if ent.dxftype() == "INSERT":
            match = re.fullmatch(r"(?:RISER_|DOOR_ENTRY_)([A-Z]+\d+)", ent.dxf.name)
            if match:
                points[match[1]] = xy(tuple(ent.dxf.insert))
                if ent.dxf.name.startswith("DOOR_ENTRY_"):
                    for primitive in ent.virtual_entities():
                        if primitive.dxftype() == "ARC":
                            entry_widths[match[1]] = round(
                                primitive.dxf.radius * scale, 5
                            )
                            break
    lines, edges, texts, zones = [], [], [], []
    footprint = None

    def primitives():
        for entry in entities:
            # A nested block can carry structural meaning even when its lines use layer 0.
            block = entry.dxf.name if entry.dxftype() == "INSERT" else ""
            for primitive, layer in _expanded_entities([entry]):
                yield (
                    primitive,
                    block
                    if structure_kind(block) and not structure_kind(layer)
                    else layer,
                )

    for index, (ent, layer) in enumerate(primitives()):
        if index >= 50000 or len(lines) > 80000:
            raise ValueError(
                "Plan too large for interactive preview. Isolate one floor."
            )
        if ent.dxftype() in ("TEXT", "MTEXT"):
            structure.labels.append(
                (*xy(tuple(ent.dxf.insert)), str(ent.dxf.text).strip())
            )
            if ent.dxftype() == "MTEXT":
                continue
            if len(texts) < 400:
                texts.append(
                    [
                        *xy(tuple(ent.dxf.insert)),
                        str(ent.dxf.text)[:35],
                        round(ent.dxf.height * scale, 4),
                    ]
                )
            continue
        if ent.dxftype() in ("ARC", "CIRCLE"):
            pts = [
                xy(tuple(p))
                for p in ent.flattening(max(0.02 / scale, ent.dxf.radius / 80))
            ]
            pairs, closed = list(zip(pts, pts[1:])), None
        else:
            pairs, closed = _segments_from_entity(ent)
            pairs = [(xy(a), xy(b)) for a, b in pairs]
        if closed and layer.upper() in ("A-OUTLINE", "A-ANNO-ZONE"):
            poly = Polygon([xy(p) for p in closed])
            if poly.is_valid:
                if layer.upper() == "A-OUTLINE":
                    footprint = poly
                else:
                    zones.append(list(poly.bounds))
            continue
        structure.add(layer, pairs)
        wall = bool(_WALL_LAYER.search(layer))
        category = "wall" if wall else ("shaft" if layer == "A-RISER" else "detail")
        for a, b in pairs:
            if a != b:
                lines.append([*a, *b, category])
                if wall:
                    edges.append((a, b))
    if footprint is None:
        outline = analysis.get("recognized", {}).get("building_outline")
        if outline and outline.get("points"):
            ox, oy = analysis.get("cad_origin_in_source_metres", [0.0, 0.0])
            candidate = Polygon([(x + ox, y + oy) for x, y in outline["points"]])
            if candidate.is_valid:
                footprint = candidate
    if not lines and footprint is not None:
        coords = list(footprint.exterior.coords)
        lines = [[*a, *b, "wall"] for a, b in zip(coords, coords[1:])]
    if not lines or len(lines) > 80000:
        raise ValueError("Select a single floor with visible CAD linework.")
    bounds = (
        min(min(x, u) for x, y, u, v, _ in lines),
        min(min(y, v) for x, y, u, v, _ in lines),
        max(max(x, u) for x, y, u, v, _ in lines),
        max(max(y, v) for x, y, u, v, _ in lines),
    )
    if footprint is not None:
        x0, y0, x1, y1 = footprint.bounds
        bounds = (
            min(bounds[0], x0),
            min(bounds[1], y0),
            max(bounds[2], x1),
            max(bounds[3], y1),
        )
    if min(bounds[2] - bounds[0], bounds[3] - bounds[1]) < 0.01:
        raise ValueError("No two-dimensional floor extents.")
    auto = _is_hk18(points, bounds) and len(zones) == 18
    polygons = []
    if edges:
        areas = build_area(MultiLineString(edges))
        for poly in getattr(areas, "geoms", [areas]):
            if poly.area > 0.0001 and 2 * poly.area / poly.length < 0.65:
                polygons.append(poly)
    if not auto:
        # A single closed detail does not mean the other double-line walls closed.
        # Supplement only uncovered axes, then merge overlaps before extrusion.
        closed_area = union_all(polygons).buffer(0.015)
        ox, oy = analysis.get("cad_origin_in_source_metres", [0.0, 0.0])
        for w in analysis.get("recognized", {}).get("wall_candidates", []):
            ends = [(x + ox, y + oy) for x, y in (w["start"], w["end"])]
            axis = LineString(ends)
            if not closed_area.covers(axis):
                polygons.append(axis.buffer(w["thickness"] / 2, cap_style=2))
    joined = union_all(polygons)
    walls = [
        _profile(poly)
        for poly in getattr(joined, "geoms", [joined])
        if poly.geom_type == "Polygon" and not poly.is_empty
    ]
    return dict(
        name=name,
        entry_widths=entry_widths,
        structure=structure.finish(walls, zones, auto),
        bounds=bounds,
        lines=lines,
        texts=texts,
        zones=zones,
        slab=_profile(footprint) if footprint is not None else None,
        walls=walls,
        height=STOREY,
        points=points,
        runs=[],
        steps=[],
        datum=DATUM,
        automatic=auto,
        mode=None,
    )


@lru_cache(maxsize=1)
def sample_scene():
    return read_scene(SAMPLE, "HK18 · 18 flats")
