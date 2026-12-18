from __future__ import annotations

import io
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable


_UNIT_SCALES = {
    1: ("inches", 0.0254),
    2: ("feet", 0.3048),
    4: ("millimetres", 0.001),
    5: ("centimetres", 0.01),
    6: ("metres", 1.0),
    7: ("kilometres", 1000.0),
    10: ("yards", 0.9144),
    14: ("decimetres", 0.1),
    21: ("US survey feet", 1200.0 / 3937.0),
}
_WALL_LAYER = re.compile(r"(?:^|[-_])(?:A[-_])?WALL(?:$|[-_])|墙|WALLS?", re.I)
_EXCLUDED_LAYER = re.compile(
    r"DIM|ANNO|TEXT|HATCH|GRID|AXIS|CENTER|家具|标注|尺寸|轴线", re.I
)
_DOOR_NAME = re.compile(r"DOOR|门", re.I)
_WINDOW_NAME = re.compile(r"WINDOW|窗", re.I)
_OUTLINE_LAYER = re.compile(
    r"OUTLINE|BOUNDARY|FOOTPRINT|EXTERIOR|PERIMETER|外墙|轮廓|建筑边界", re.I
)
_PLAN_VIEW_NAME = re.compile(r"(?:^|\W)(?:PLAN|FLOOR|PL)(?:$|\W)|平面", re.I)
_ELEVATION_VIEW_NAME = re.compile(
    r"(?:^|\W)(?:FRONT|REAR|BACK|LEFT|RIGHT|ELEVATION|SECTION|"
    r"FR|RS|BK|LS)(?:$|\W)|立面|剖面",
    re.I,
)
_MAX_ENTITIES = 50_000
_MAX_SEGMENTS = 1_500
_MAX_WALLS = 120
_MIN_PARALLEL_OVERLAP_RATIO = 0.55
_AUTO_WALL_CONFIDENCE = 0.80
_AUTO_DOOR_CONFIDENCE = 0.75
_OUTLINE_WALL_CONFIDENCE = 0.70
_MIN_OUTLINE_SIDE_COVERAGE = 0.45
_MAX_ROOM_CLOSURE_GAP = 1.50


def _xy(value: Any) -> tuple[float, float]:
    return float(value[0]), float(value[1])


def _distance(start: tuple[float, float], end: tuple[float, float]) -> float:
    return math.hypot(end[0] - start[0], end[1] - start[1])


def _wall_follows_outline(
    wall: dict[str, Any],
    outline: dict[str, Any] | None,
) -> bool:
    """Return whether a wall centreline is supported by one outline edge."""
    if outline is None:
        return False
    points = [tuple(point) for point in outline.get("points", [])]
    if len(points) < 3:
        return False
    wall_start = tuple(wall["start"])
    wall_end = tuple(wall["end"])
    wall_vector = (
        wall_end[0] - wall_start[0],
        wall_end[1] - wall_start[1],
    )
    wall_length = math.hypot(*wall_vector)
    if wall_length <= 1e-9:
        return False
    tolerance = max(0.08, wall["thickness"])
    angular_tolerance = math.sin(math.radians(3.0))
    for edge_start, edge_end in zip(points, points[1:] + points[:1]):
        edge_vector = (
            edge_end[0] - edge_start[0],
            edge_end[1] - edge_start[1],
        )
        edge_length = math.hypot(*edge_vector)
        if edge_length <= 1e-9:
            continue
        cross = abs(
            wall_vector[0] * edge_vector[1]
            - wall_vector[1] * edge_vector[0]
        )
        if cross / (wall_length * edge_length) > angular_tolerance:
            continue
        distances = []
        projections = []
        for point in (wall_start, wall_end):
            relative = (point[0] - edge_start[0], point[1] - edge_start[1])
            distances.append(
                abs(relative[0] * edge_vector[1] - relative[1] * edge_vector[0])
                / edge_length
            )
            projections.append(
                (relative[0] * edge_vector[0] + relative[1] * edge_vector[1])
                / (edge_length * edge_length)
            )
        if max(distances) > tolerance:
            continue
        overlap_fraction = max(
            0.0,
            min(max(projections), 1.0) - max(min(projections), 0.0),
        )
        if overlap_fraction * edge_length >= min(wall_length * 0.5, 0.10):
            return True
    return False


def _polyline_points(entity: Any) -> tuple[list[tuple[float, float]], bool]:
    kind = entity.dxftype()
    if kind == "LWPOLYLINE":
        points = [(float(x), float(y)) for x, y in entity.get_points("xy")]
        return points, bool(entity.closed)
    if kind == "POLYLINE" and getattr(entity, "is_2d_polyline", False):
        points = [_xy(vertex.dxf.location) for vertex in entity.vertices]
        return points, bool(entity.is_closed)
    return [], False


def _expanded_entities(
    entities: Iterable[Any],
    *,
    inherited_layer: str | None = None,
    depth: int = 0,
) -> Iterable[tuple[Any, str]]:
    for entity in entities:
        layer = str(getattr(entity.dxf, "layer", "0") or "0")
        effective_layer = inherited_layer if layer == "0" and inherited_layer else layer
        if entity.dxftype() == "INSERT" and depth < 3:
            try:
                yield from _expanded_entities(
                    entity.virtual_entities(),
                    inherited_layer=effective_layer,
                    depth=depth + 1,
                )
            except Exception:
                continue
        else:
            yield entity, effective_layer


def _segments_from_entity(
    entity: Any,
) -> tuple[list[tuple[tuple[float, float], tuple[float, float]]], list[tuple[float, float]] | None]:
    kind = entity.dxftype()
    if kind == "LINE":
        return [(_xy(entity.dxf.start), _xy(entity.dxf.end))], None
    points, closed = _polyline_points(entity)
    if len(points) < 2:
        return [], None
    segments = list(zip(points, points[1:]))
    if closed:
        segments.append((points[-1], points[0]))
    return segments, points if closed and len(points) >= 3 else None


def _unit_info(document: Any, source_span: float) -> tuple[str, float, bool]:
    code = int(document.header.get("$INSUNITS", 0) or 0)
    if code in _UNIT_SCALES:
        name, scale = _UNIT_SCALES[code]
        return name, scale, False
    if source_span >= 500.0:
        return "millimetres (inferred)", 0.001, True
    return "metres (inferred)", 1.0, True


def _signed_area(points: list[tuple[float, float]]) -> float:
    return 0.5 * sum(
        points[index][0] * points[(index + 1) % len(points)][1]
        - points[(index + 1) % len(points)][0] * points[index][1]
        for index in range(len(points))
    )


def _wall_pair(
    first: dict[str, Any],
    second: dict[str, Any],
) -> dict[str, Any] | None:
    a0, a1 = first["start"], first["end"]
    b0, b1 = second["start"], second["end"]
    length_a = _distance(a0, a1)
    length_b = _distance(b0, b1)
    if min(length_a, length_b) < 0.5:
        return None
    ux, uy = (a1[0] - a0[0]) / length_a, (a1[1] - a0[1]) / length_a
    vx, vy = (b1[0] - b0[0]) / length_b, (b1[1] - b0[1]) / length_b
    alignment = ux * vx + uy * vy
    if abs(alignment) < math.cos(math.radians(2.0)):
        return None
    if alignment < 0:
        b0, b1 = b1, b0
    nx, ny = -uy, ux
    offset_a = (b0[0] - a0[0]) * nx + (b0[1] - a0[1]) * ny
    offset_b = (b1[0] - a0[0]) * nx + (b1[1] - a0[1]) * ny
    width = abs((offset_a + offset_b) / 2.0)
    if not 0.06 <= width <= 0.60 or abs(offset_a - offset_b) > 0.04:
        return None
    t0 = (b0[0] - a0[0]) * ux + (b0[1] - a0[1]) * uy
    t1 = (b1[0] - a0[0]) * ux + (b1[1] - a0[1]) * uy
    overlap_start = max(0.0, min(t0, t1))
    overlap_end = min(length_a, max(t0, t1))
    overlap = overlap_end - overlap_start
    overlap_ratio = overlap / min(length_a, length_b)
    if overlap < 0.5 or overlap_ratio < _MIN_PARALLEL_OVERLAP_RATIO:
        return None
    signed_offset = (offset_a + offset_b) / 2.0
    centre_start = (
        a0[0] + ux * overlap_start + nx * signed_offset / 2.0,
        a0[1] + uy * overlap_start + ny * signed_offset / 2.0,
    )
    centre_end = (
        a0[0] + ux * overlap_end + nx * signed_offset / 2.0,
        a0[1] + uy * overlap_end + ny * signed_offset / 2.0,
    )
    return {
        "start": centre_start,
        "end": centre_end,
        "length": overlap,
        "thickness": width,
        "layer": first["layer"],
        "overlap_ratio": overlap_ratio,
        "source_handles": sorted(
            {
                handle
                for item in (first, second)
                for handle in item.get("source_handles", [])
                if handle
            }
        ),
        "evidence": "mutual_parallel_pair",
    }


def _detect_double_line_walls(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reconstruct physical walls from mutually best double-line pairs.

    The pairing and confidence strategy adapts the geometry fallback described
    by Codedrin/floor-plan-exit-router (MIT).  Mutual pairing prevents a dense
    cluster of parallel detail lines from becoming many overlapping walls.
    """
    usable = [
        segment
        for segment in segments
        if not _EXCLUDED_LAYER.search(segment["layer"])
        and _distance(segment["start"], segment["end"]) >= 0.5
    ]
    wall_layer_segments = [
        segment for segment in usable if _WALL_LAYER.search(segment["layer"])
    ]
    candidates = wall_layer_segments or usable
    candidates = sorted(
        candidates,
        key=lambda item: _distance(item["start"], item["end"]),
        reverse=True,
    )[:_MAX_SEGMENTS]
    by_layer: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for segment in candidates:
        by_layer[segment["layer"]].append(segment)

    detected: list[dict[str, Any]] = []
    for layer, layer_segments in by_layer.items():
        matches: list[tuple[int, int, dict[str, Any]]] = []
        for index, first in enumerate(layer_segments):
            for second_index, second in enumerate(
                layer_segments[index + 1 :], start=index + 1
            ):
                match = _wall_pair(first, second)
                if match is not None:
                    matches.append((index, second_index, match))

        if not matches:
            continue

        thickness_bins: dict[int, float] = defaultdict(float)
        for _, _, match in matches:
            bucket = round(match["thickness"] / 0.025)
            thickness_bins[bucket] += match["length"] * match["overlap_ratio"]
        typical_thickness = max(thickness_bins, key=thickness_bins.get) * 0.025

        best_partner: dict[int, tuple[int, float, dict[str, Any]]] = {}
        for first_index, second_index, match in matches:
            thickness_score = max(
                0.0,
                1.0
                - abs(match["thickness"] - typical_thickness)
                / max(typical_thickness, 0.1),
            )
            length_score = min(match["length"] / 3.0, 1.0)
            layer_score = 1.0 if _WALL_LAYER.search(layer) else 0.0
            score = (
                0.50 * match["overlap_ratio"]
                + 0.20 * thickness_score
                + 0.20 * length_score
                + 0.10 * layer_score
            )
            match["confidence"] = round(min(score, 0.99), 3)
            match["typical_thickness"] = round(typical_thickness, 4)
            for owner, partner in (
                (first_index, second_index),
                (second_index, first_index),
            ):
                current = best_partner.get(owner)
                if current is None or score > current[1]:
                    best_partner[owner] = (partner, score, match)

        used: set[int] = set()
        for first_index in sorted(best_partner):
            second_index, _, match = best_partner[first_index]
            if first_index in used or second_index in used:
                continue
            reverse = best_partner.get(second_index)
            if reverse is None or reverse[0] != first_index:
                continue
            used.update((first_index, second_index))
            detected.append(match)
            if len(detected) >= _MAX_WALLS:
                break
        if len(detected) >= _MAX_WALLS:
            break

    for index, wall in enumerate(detected):
        tolerance = max(0.12, wall["thickness"] * 1.5)
        connected = any(
            index != other_index
            and any(
                _distance(endpoint, other_endpoint) <= tolerance
                for endpoint in (wall["start"], wall["end"])
                for other_endpoint in (other["start"], other["end"])
            )
            for other_index, other in enumerate(detected)
        )
        wall["connected_to_wall"] = connected
        if connected:
            wall["confidence"] = round(min(wall["confidence"] + 0.08, 0.99), 3)
        wall["evidence_details"] = [
            "mutually best parallel faces",
            f"{wall['overlap_ratio']:.0%} overlap of the shorter face",
            f"thickness cluster {wall['typical_thickness']:.3f} m",
        ]
        if connected:
            wall["evidence_details"].append("connected wall endpoint")

    detected.sort(
        key=lambda item: (item["confidence"], item["length"]), reverse=True
    )
    return detected[:_MAX_WALLS]


def _orientation(
    start: tuple[float, float],
    end: tuple[float, float],
    point: tuple[float, float],
) -> float:
    return (end[0] - start[0]) * (point[1] - start[1]) - (
        end[1] - start[1]
    ) * (point[0] - start[0])


def _segments_cross(
    first_start: tuple[float, float],
    first_end: tuple[float, float],
    second_start: tuple[float, float],
    second_end: tuple[float, float],
) -> bool:
    first_a = _orientation(first_start, first_end, second_start)
    first_b = _orientation(first_start, first_end, second_end)
    second_a = _orientation(second_start, second_end, first_start)
    second_b = _orientation(second_start, second_end, first_end)
    epsilon = 1e-9
    return (
        (first_a > epsilon and first_b < -epsilon)
        or (first_a < -epsilon and first_b > epsilon)
    ) and (
        (second_a > epsilon and second_b < -epsilon)
        or (second_a < -epsilon and second_b > epsilon)
    )


def _polygon_self_intersects(points: list[tuple[float, float]]) -> bool:
    edges = list(zip(points, points[1:] + points[:1]))
    for first_index, (first_start, first_end) in enumerate(edges):
        for second_index in range(first_index + 1, len(edges)):
            if second_index == first_index + 1 or (
                first_index == 0 and second_index == len(edges) - 1
            ):
                continue
            second_start, second_end = edges[second_index]
            if _segments_cross(first_start, first_end, second_start, second_end):
                return True
    return False


def _score_outline(
    polygon: dict[str, Any],
    *,
    drawing_width: float,
    drawing_height: float,
) -> dict[str, Any]:
    points = polygon["raw_points"]
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    polygon_width = max(xs) - min(xs)
    polygon_height = max(ys) - min(ys)
    drawing_area = max(drawing_width * drawing_height, 1e-9)
    area_ratio = polygon["area"] / drawing_area
    width_ratio = polygon_width / max(drawing_width, 1e-9)
    height_ratio = polygon_height / max(drawing_height, 1e-9)
    span_ratio = min(width_ratio, height_ratio)
    layer_hint = bool(_OUTLINE_LAYER.search(polygon["layer"]))
    self_intersects = _polygon_self_intersects(points)
    score = (
        0.50 * min(area_ratio / 0.60, 1.0)
        + 0.30 * min(span_ratio / 0.60, 1.0)
        + 0.20 * float(layer_hint)
    )
    eligible = (
        not self_intersects
        and area_ratio >= (0.05 if layer_hint else 0.15)
        and span_ratio >= 0.35
        and score >= 0.65
    )
    return {
        "layer": polygon["layer"],
        "area": polygon["area"],
        "points": [_round_point(point) for point in points],
        "source_handles": polygon.get("source_handles", []),
        "area_ratio": round(area_ratio, 4),
        "span_ratio": round(span_ratio, 4),
        "self_intersects": self_intersects,
        "outline_confidence": round(min(score, 0.99), 3),
        "outline_eligible": eligible,
    }


def _merge_intervals(
    intervals: list[tuple[float, float]],
    *,
    tolerance: float,
) -> list[tuple[float, float]]:
    merged: list[list[float]] = []
    for start, end in sorted((min(a, b), max(a, b)) for a, b in intervals):
        if not merged or start > merged[-1][1] + tolerance:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(start, end) for start, end in merged]


def _axis_wall_clusters(
    walls: list[dict[str, Any]],
    *,
    horizontal: bool,
    coordinate_tolerance: float,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    angular_tolerance = math.tan(math.radians(3.0))
    for wall in walls:
        if wall["confidence"] < _OUTLINE_WALL_CONFIDENCE:
            continue
        start, end = wall["start"], wall["end"]
        dx, dy = end[0] - start[0], end[1] - start[1]
        axis_aligned = (
            abs(dy) <= max(abs(dx), 1e-9) * angular_tolerance
            if horizontal
            else abs(dx) <= max(abs(dy), 1e-9) * angular_tolerance
        )
        if not axis_aligned:
            continue
        coordinate = (
            (start[1] + end[1]) / 2.0
            if horizontal
            else (start[0] + end[0]) / 2.0
        )
        interval = (
            (start[0], end[0]) if horizontal else (start[1], end[1])
        )
        entries.append(
            {
                "coordinate": coordinate,
                "interval": interval,
                "length": wall["length"],
                "confidence": wall["confidence"],
                "source_handles": wall.get("source_handles", []),
            }
        )

    clusters: list[dict[str, Any]] = []
    for entry in sorted(entries, key=lambda item: item["coordinate"]):
        if (
            not clusters
            or entry["coordinate"] - clusters[-1]["coordinate"]
            > coordinate_tolerance
        ):
            clusters.append({"coordinate": entry["coordinate"], "entries": [entry]})
            continue
        cluster = clusters[-1]
        cluster["entries"].append(entry)
        total_weight = sum(item["length"] for item in cluster["entries"])
        cluster["coordinate"] = sum(
            item["coordinate"] * item["length"] for item in cluster["entries"]
        ) / total_weight
    return clusters


def _side_support(
    cluster: dict[str, Any],
    *,
    span_start: float,
    span_end: float,
    merge_tolerance: float,
) -> dict[str, Any]:
    span = max(span_end - span_start, 1e-9)
    intervals = []
    for entry in cluster["entries"]:
        start, end = sorted(entry["interval"])
        clipped_start = max(start, span_start)
        clipped_end = min(end, span_end)
        if clipped_end > clipped_start:
            intervals.append((clipped_start, clipped_end))
    merged = _merge_intervals(intervals, tolerance=merge_tolerance)
    covered = sum(end - start for start, end in merged)
    total_length = sum(entry["length"] for entry in cluster["entries"])
    confidence = sum(
        entry["confidence"] * entry["length"] for entry in cluster["entries"]
    ) / max(total_length, 1e-9)
    return {
        "coordinate": cluster["coordinate"],
        "coverage": min(covered / span, 1.0),
        "confidence": confidence,
        "intervals": merged,
        "source_handles": sorted(
            {
                handle
                for entry in cluster["entries"]
                for handle in entry["source_handles"]
                if handle
            }
        ),
    }


def _opening_gaps(
    side: str,
    support: dict[str, Any],
    *,
    outline_confidence: float,
) -> list[dict[str, Any]]:
    candidates = []
    intervals = support["intervals"]
    for first, second in zip(intervals, intervals[1:]):
        gap_start, gap_end = first[1], second[0]
        width = gap_end - gap_start
        if not 0.45 <= width <= 2.40:
            continue
        coordinate = support["coordinate"]
        if side in {"bottom", "top"}:
            start = (gap_start, coordinate)
            end = (gap_end, coordinate)
        else:
            start = (coordinate, gap_start)
            end = (coordinate, gap_end)
        candidates.append(
            {
                "side": side,
                "start": _round_point(start),
                "end": _round_point(end),
                "width": round(width, 4),
                "classification": "unclassified",
                "evidence": "gap_between_perimeter_wall_segments",
                "confidence": round(
                    min((support["confidence"] + outline_confidence) / 2.0, 0.95),
                    3,
                ),
            }
        )
    return candidates


def _recover_wall_network_outline(
    walls: list[dict[str, Any]],
    *,
    drawing_width: float,
    drawing_height: float,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Recover a rectilinear envelope only when all four sides have wall evidence."""
    thicknesses = sorted(
        wall["thickness"]
        for wall in walls
        if wall["confidence"] >= _OUTLINE_WALL_CONFIDENCE
    )
    if not thicknesses:
        return None, []
    median_thickness = thicknesses[len(thicknesses) // 2]
    coordinate_tolerance = max(0.08, min(median_thickness * 1.75, 0.30))
    horizontal = _axis_wall_clusters(
        walls,
        horizontal=True,
        coordinate_tolerance=coordinate_tolerance,
    )
    vertical = _axis_wall_clusters(
        walls,
        horizontal=False,
        coordinate_tolerance=coordinate_tolerance,
    )
    if len(horizontal) < 2 or len(vertical) < 2:
        return None, []

    bottom_cluster, top_cluster = horizontal[0], horizontal[-1]
    left_cluster, right_cluster = vertical[0], vertical[-1]
    left = left_cluster["coordinate"]
    right = right_cluster["coordinate"]
    bottom = bottom_cluster["coordinate"]
    top = top_cluster["coordinate"]
    width, height = right - left, top - bottom
    if width < 1.0 or height < 1.0:
        return None, []

    merge_tolerance = max(0.12, median_thickness * 1.5)
    supports = {
        "bottom": _side_support(
            bottom_cluster,
            span_start=left,
            span_end=right,
            merge_tolerance=merge_tolerance,
        ),
        "right": _side_support(
            right_cluster,
            span_start=bottom,
            span_end=top,
            merge_tolerance=merge_tolerance,
        ),
        "top": _side_support(
            top_cluster,
            span_start=left,
            span_end=right,
            merge_tolerance=merge_tolerance,
        ),
        "left": _side_support(
            left_cluster,
            span_start=bottom,
            span_end=top,
            merge_tolerance=merge_tolerance,
        ),
    }
    coverage_values = [support["coverage"] for support in supports.values()]
    confidence_values = [support["confidence"] for support in supports.values()]
    area_ratio = (width * height) / max(drawing_width * drawing_height, 1e-9)
    outline_confidence = (
        0.40 * min(coverage_values)
        + 0.30 * (sum(coverage_values) / len(coverage_values))
        + 0.30 * (sum(confidence_values) / len(confidence_values))
    )
    eligible = (
        min(coverage_values) >= _MIN_OUTLINE_SIDE_COVERAGE
        and min(confidence_values) >= _OUTLINE_WALL_CONFIDENCE
        and area_ratio >= 0.15
        and outline_confidence >= 0.65
    )
    if not eligible:
        return None, []

    rounded_confidence = round(min(outline_confidence, 0.95), 3)
    points = [(left, bottom), (right, bottom), (right, top), (left, top)]
    outline = {
        "layer": "__wall_network__",
        "area": round(width * height, 4),
        "points": [_round_point(point) for point in points],
        "source_handles": sorted(
            {
                handle
                for support in supports.values()
                for handle in support["source_handles"]
            }
        ),
        "area_ratio": round(area_ratio, 4),
        "span_ratio": round(
            min(
                width / max(drawing_width, 1e-9),
                height / max(drawing_height, 1e-9),
            ),
            4,
        ),
        "self_intersects": False,
        "outline_confidence": rounded_confidence,
        "outline_eligible": True,
        "evidence": "wall_network_envelope",
        "side_coverage": {
            side: round(support["coverage"], 3)
            for side, support in supports.items()
        },
        "evidence_details": [
            "four extreme orthogonal wall-axis clusters",
            "each side meets the minimum wall coverage threshold",
            "perimeter gaps are retained as unclassified opening candidates",
        ],
    }
    openings = [
        candidate
        for side, support in supports.items()
        for candidate in _opening_gaps(
            side,
            support,
            outline_confidence=rounded_confidence,
        )
    ]
    return outline, openings


def _angle_distance(first: float, second: float) -> float:
    difference = abs((first - second) % 360.0)
    return min(difference, 360.0 - difference)


def _arc_sweep(start_angle: float, end_angle: float) -> float:
    return (end_angle - start_angle) % 360.0


def _detect_door_candidates(
    arcs: list[dict[str, Any]],
    walls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Match a door-swing arc to a gap in a supported wall-axis cluster."""
    thicknesses = sorted(
        wall["thickness"]
        for wall in walls
        if wall["confidence"] >= _OUTLINE_WALL_CONFIDENCE
    )
    if not thicknesses:
        return []
    median_thickness = thicknesses[len(thicknesses) // 2]
    cluster_tolerance = max(0.08, min(median_thickness * 1.75, 0.30))
    clusters = [
        (horizontal, cluster)
        for horizontal in (True, False)
        for cluster in _axis_wall_clusters(
            walls,
            horizontal=horizontal,
            coordinate_tolerance=cluster_tolerance,
        )
    ]
    candidates = []
    for arc_index, arc in enumerate(arcs, start=1):
        radius = arc["radius"]
        sweep = _arc_sweep(arc["start_angle"], arc["end_angle"])
        if not 0.55 <= radius <= 1.20 or not 55.0 <= sweep <= 125.0:
            continue
        centre = arc["center"]
        best: dict[str, Any] | None = None
        for horizontal, cluster in clusters:
            coordinate = cluster["coordinate"]
            perpendicular = abs(
                centre[1] - coordinate if horizontal else centre[0] - coordinate
            )
            if perpendicular > max(0.25, median_thickness * 2.5):
                continue
            intervals = _merge_intervals(
                [entry["interval"] for entry in cluster["entries"]],
                tolerance=max(0.12, median_thickness * 1.5),
            )
            projection = centre[0] if horizontal else centre[1]
            axis_angles = (0.0, 180.0) if horizontal else (90.0, 270.0)
            radial_error = min(
                _angle_distance(angle, axis_angle)
                for angle in (arc["start_angle"], arc["end_angle"])
                for axis_angle in axis_angles
            )
            if radial_error > 15.0:
                continue
            for first, second in zip(intervals, intervals[1:]):
                gap_start, gap_end = first[1], second[0]
                gap_width = gap_end - gap_start
                if not 0.55 <= gap_width <= 1.60:
                    continue
                if not gap_start - 0.20 <= projection <= gap_end + 0.20:
                    continue
                width_fit = max(0.0, 1.0 - abs(gap_width - radius) / 1.2)
                score = (
                    0.50 * max(0.0, 1.0 - abs(sweep - 90.0) / 35.0)
                    + 0.15 * width_fit
                    + 0.20 * max(0.0, 1.0 - radial_error / 15.0)
                    + 0.15 * max(0.0, 1.0 - perpendicular / 0.25)
                )
                candidate = {
                    "name": f"CAD Door Candidate {arc_index}",
                    "classification": "door",
                    "hinge": _round_point(centre),
                    "opening_center": _round_point(
                        (
                            ((gap_start + gap_end) / 2.0, coordinate)
                            if horizontal
                            else (coordinate, (gap_start + gap_end) / 2.0)
                        )
                    ),
                    "width": round(radius, 4),
                    "wall_axis": "horizontal" if horizontal else "vertical",
                    "wall_coordinate": round(coordinate, 4),
                    "gap": [round(gap_start, 4), round(gap_end, 4)],
                    "swing_degrees": round(sweep, 2),
                    "confidence": round(min(score, 0.97), 3),
                    "evidence": "swing_arc_in_collinear_wall_gap",
                    "source_handles": arc.get("source_handles", []),
                    "generation_ready": False,
                    "review_reason": (
                        "The gap must be consolidated into a continuous host wall before "
                        "creating an IFC hosted door and opening relationship."
                    ),
                }
                if best is None or candidate["confidence"] > best["confidence"]:
                    best = candidate
        if best is not None and best["confidence"] >= 0.70:
            candidates.append(best)
    return candidates


def _prepare_door_generation_candidates(
    candidates: list[dict[str, Any]],
    walls: list[dict[str, Any]],
) -> None:
    """Add deterministic hosted-door geometry to well-supported swing candidates."""
    supported_thicknesses = sorted(
        wall["thickness"]
        for wall in walls
        if wall["confidence"] >= _AUTO_WALL_CONFIDENCE
    )
    if not supported_thicknesses:
        return
    host_thickness = supported_thicknesses[len(supported_thicknesses) // 2]
    for candidate in candidates:
        if candidate["confidence"] < _AUTO_DOOR_CONFIDENCE:
            continue
        gap_start, gap_end = candidate["gap"]
        coordinate = candidate["wall_coordinate"]
        horizontal = candidate["wall_axis"] == "horizontal"
        opening_center = candidate["opening_center"]
        centre_projection = opening_center[0] if horizontal else opening_center[1]
        distance_from_start = centre_projection - gap_start
        half_width = candidate["width"] / 2.0
        host_length = gap_end - gap_start
        if (
            distance_from_start - half_width < -1e-9
            or distance_from_start + half_width > host_length + 1e-9
        ):
            continue
        candidate["host_start"] = _round_point(
            (gap_start, coordinate) if horizontal else (coordinate, gap_start)
        )
        candidate["host_end"] = _round_point(
            (gap_end, coordinate) if horizontal else (coordinate, gap_end)
        )
        candidate["host_wall_thickness"] = round(host_thickness, 4)
        candidate["distance_from_host_start"] = round(distance_from_start, 4)
        candidate["height"] = 2.1
        candidate["height_source"] = "reviewable_standard_default"
        candidate["generation_ready"] = True
        candidate["review_reason"] = (
            "The swing arc and collinear wall gap support a hosted door and bridge wall; "
            "the 2.1 m height is a reviewable default because the plan has no door height."
        )


def _detect_window_candidates(
    perimeter_gaps: list[dict[str, Any]],
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Classify perimeter gaps containing parallel frame runs and jamb lines."""
    candidates = []
    angular_tolerance = math.tan(math.radians(2.0))
    for gap_index, gap in enumerate(perimeter_gaps, start=1):
        start = tuple(gap["start"])
        end = tuple(gap["end"])
        horizontal = gap["side"] in {"bottom", "top"}
        coordinate = start[1] if horizontal else start[0]
        gap_start, gap_end = sorted(
            (start[0], end[0]) if horizontal else (start[1], end[1])
        )
        width = gap_end - gap_start
        parallel_intervals: list[tuple[float, float]] = []
        parallel_bins: set[int] = set()
        jamb_count = 0
        for segment in segments:
            segment_start, segment_end = segment["start"], segment["end"]
            dx = segment_end[0] - segment_start[0]
            dy = segment_end[1] - segment_start[1]
            length = math.hypot(dx, dy)
            if length < 0.05:
                continue
            is_parallel = (
                abs(dy) <= max(abs(dx), 1e-9) * angular_tolerance
                if horizontal
                else abs(dx) <= max(abs(dy), 1e-9) * angular_tolerance
            )
            midpoint = (
                (segment_start[0] + segment_end[0]) / 2.0,
                (segment_start[1] + segment_end[1]) / 2.0,
            )
            perpendicular_distance = abs(
                midpoint[1] - coordinate
                if horizontal
                else midpoint[0] - coordinate
            )
            if perpendicular_distance > 0.20:
                continue
            projection = (
                (segment_start[0], segment_end[0])
                if horizontal
                else (segment_start[1], segment_end[1])
            )
            projected_start, projected_end = sorted(projection)
            overlap_start = max(gap_start, projected_start)
            overlap_end = min(gap_end, projected_end)
            overlap = overlap_end - overlap_start
            if is_parallel and overlap >= 0.08:
                parallel_intervals.append((overlap_start, overlap_end))
                parallel_bins.add(round(perpendicular_distance / 0.015))
                continue
            is_perpendicular = (
                abs(dx) <= max(abs(dy), 1e-9) * angular_tolerance
                if horizontal
                else abs(dy) <= max(abs(dx), 1e-9) * angular_tolerance
            )
            projection_midpoint = midpoint[0] if horizontal else midpoint[1]
            if (
                is_perpendicular
                and length <= 0.30
                and gap_start - 0.15 <= projection_midpoint <= gap_end + 0.15
            ):
                jamb_count += 1
        merged = _merge_intervals(parallel_intervals, tolerance=0.05)
        coverage = sum(end_value - start_value for start_value, end_value in merged) / max(
            width, 1e-9
        )
        if coverage < 0.50 or (len(parallel_bins) < 2 and jamb_count < 2):
            continue
        confidence = (
            0.55 * min(coverage, 1.0)
            + 0.25 * min(len(parallel_bins) / 3.0, 1.0)
            + 0.20 * min(jamb_count / 2.0, 1.0)
        )
        candidates.append(
            {
                "name": f"CAD Window Candidate {gap_index}",
                "classification": "window",
                "side": gap["side"],
                "start": gap["start"],
                "end": gap["end"],
                "width": gap["width"],
                "confidence": round(min(confidence, 0.95), 3),
                "evidence": "parallel_frame_runs_and_jambs_in_perimeter_gap",
                "parallel_coverage": round(min(coverage, 1.0), 3),
                "frame_run_count": len(parallel_bins),
                "jamb_line_count": jamb_count,
                "generation_ready": False,
                "review_reason": (
                    "The perimeter wall must be consolidated into a continuous host, "
                    "and sill height must be confirmed from elevation evidence."
                ),
            }
        )
    return candidates


def _elevation_side(name: str) -> str | None:
    rules = (
        ("bottom", r"(?:^|\W)(?:FRONT|FR)(?:$|\W)"),
        ("top", r"(?:^|\W)(?:BACK|REAR|BK)(?:$|\W)"),
        ("right", r"(?:^|\W)(?:RIGHT|RS)(?:$|\W)"),
        ("left", r"(?:^|\W)(?:LEFT|LS)(?:$|\W)"),
    )
    return next(
        (side for side, pattern in rules if re.search(pattern, name, re.I)),
        None,
    )


def _window_profiles_from_elevations(
    top_level: list[Any],
    *,
    scale: float,
) -> dict[str, dict[str, Any]]:
    """Extract window profiles and horizontal positions from named elevations."""
    profiles: dict[str, dict[str, Any]] = {}
    bin_size = 0.05
    for insert in top_level:
        if insert.dxftype() != "INSERT":
            continue
        name = str(insert.dxf.name)
        side = _elevation_side(name)
        if side is None:
            continue
        verticals = []
        horizontals = []
        for entity, _ in _expanded_entities([insert]):
            for start, end in _segments_from_entity(entity)[0]:
                dx = abs(end[0] - start[0]) * scale
                dy = abs(end[1] - start[1]) * scale
                low, high = sorted((start[1] * scale, end[1] * scale))
                length = high - low
                if dx <= 0.003 and 0.40 <= length <= 2.30:
                    x = (start[0] + end[0]) * scale / 2.0
                    verticals.append((x, low, high, length))
                elif dy <= 0.003 and 0.30 <= dx <= 3.50:
                    x_start, x_end = sorted((start[0] * scale, end[0] * scale))
                    y = (start[1] + end[1]) * scale / 2.0
                    horizontals.append((x_start, x_end, y))
        if not verticals:
            continue
        baseline_counts = Counter(
            round(low / bin_size) * bin_size
            for _, low, _, length in verticals
            if 1.70 <= length <= 2.30
        )
        supported_baselines = [
            value for value, count in baseline_counts.items() if count >= 2
        ]
        if not supported_baselines:
            continue
        baseline = min(supported_baselines)
        profile_counts = Counter(
            (
                round(low / bin_size) * bin_size,
                round(high / bin_size) * bin_size,
            )
            for _, low, high, _ in verticals
        )
        candidates = []
        for (low, high), count in profile_counts.items():
            sill_height = low - baseline
            height = high - low
            if (
                count >= 2
                and 0.04 <= sill_height <= 1.80
                and 0.40 <= height <= 2.30
                and high - baseline <= 2.60
            ):
                candidates.append((height, count, low, high, sill_height))
        if not candidates:
            continue
        height, count, low, high, sill_height = max(
            candidates,
            key=lambda item: (item[0], item[1]),
        )

        facade_verticals = [
            (x, candidate_high)
            for x, candidate_low, candidate_high, _ in verticals
            if abs(candidate_low - baseline) <= 0.08
            and 1.50 <= candidate_high - candidate_low <= 2.50
        ]
        if len(facade_verticals) >= 2:
            facade_start = min(x for x, _ in facade_verticals)
            facade_end = max(x for x, _ in facade_verticals)
        else:
            facade_start = min(x for x, _, _, _ in verticals)
            facade_end = max(x for x, _, _, _ in verticals)

        instance_candidates: list[dict[str, float]] = []
        grouped_profiles: dict[tuple[float, float], list[float]] = defaultdict(list)
        for x, candidate_low, candidate_high, _ in verticals:
            grouped_profiles[
                (
                    round(candidate_low / bin_size) * bin_size,
                    round(candidate_high / bin_size) * bin_size,
                )
            ].append(x)
        for (candidate_low, candidate_high), x_values in grouped_profiles.items():
            candidate_sill = candidate_low - baseline
            candidate_height = candidate_high - candidate_low
            if (
                len(x_values) < 2
                or candidate_high - baseline < 1.30
                or not 0.04 <= candidate_sill <= 1.80
                or not 0.40 <= candidate_height <= 2.30
            ):
                continue
            x_bands: list[list[float]] = []
            for x in sorted(x_values):
                if not x_bands or x - x_bands[-1][-1] > 0.08:
                    x_bands.append([x])
                else:
                    x_bands[-1].append(x)
            positions = [sum(band) / len(band) for band in x_bands]
            clusters: list[list[float]] = []
            if len(positions) == 2:
                clusters = [positions]
            else:
                for x in positions:
                    if not clusters or x - clusters[-1][-1] > 1.00:
                        clusters.append([x])
                    else:
                        clusters[-1].append(x)
            for cluster in clusters:
                if len(cluster) < 2:
                    continue
                window_start, window_end = cluster[0], cluster[-1]
                window_width = window_end - window_start
                if 0.30 <= window_width <= 3.50:
                    instance_candidates.append(
                        {
                            "start": window_start,
                            "end": window_end,
                            "width": window_width,
                            "sill_height": candidate_sill,
                            "height": candidate_height,
                            "frame_line_count": float(len(x_values)),
                        }
                    )

        # Occluding furniture often hides the lower part of a full-height opening.
        # A connected head line and two deep jambs still retain its exact width and
        # horizontal position, so recover that opening without treating furniture as
        # facade glazing.
        for x_start, x_end, y in horizontals:
            if not 1.30 <= y - baseline <= 2.60:
                continue
            left_jambs = [
                item
                for item in verticals
                if abs(item[0] - x_start) <= 0.035
                and abs(item[2] - y) <= 0.08
                and item[3] >= 1.00
            ]
            right_jambs = [
                item
                for item in verticals
                if abs(item[0] - x_end) <= 0.035
                and abs(item[2] - y) <= 0.08
                and item[3] >= 1.00
            ]
            if not left_jambs or not right_jambs:
                continue
            left_jamb = max(left_jambs, key=lambda item: item[3])
            right_jamb = max(right_jambs, key=lambda item: item[3])
            low_difference = abs(left_jamb[1] - right_jamb[1])
            if low_difference <= 0.10:
                opening_low = (left_jamb[1] + right_jamb[1]) / 2.0
            elif min(left_jamb[1], right_jamb[1]) - baseline <= 0.40:
                opening_low = baseline + 0.05
            else:
                continue
            opening_sill = opening_low - baseline
            opening_height = y - opening_low
            if (
                0.04 <= opening_sill <= 1.80
                and 0.40 <= opening_height <= 2.30
            ):
                instance_candidates.append(
                    {
                        "start": x_start,
                        "end": x_end,
                        "width": x_end - x_start,
                        "sill_height": opening_sill,
                        "height": opening_height,
                        "frame_line_count": 2.0,
                    }
                )

        instances: list[dict[str, Any]] = []
        for candidate in sorted(
            instance_candidates,
            key=lambda item: (item["start"], -item["width"]),
        ):
            matching = [
                item
                for item in instances
                if min(item["end"], candidate["end"])
                - max(item["start"], candidate["start"])
                >= 0.55 * min(item["width"], candidate["width"])
            ]
            if matching:
                current = matching[0]
                if candidate["width"] > current["width"]:
                    instances[instances.index(current)] = candidate
                continue
            instances.append(candidate)

        facade_span = facade_end - facade_start
        public_instances = []
        if facade_span >= 1.0:
            for instance in instances:
                centre = (instance["start"] + instance["end"]) / 2.0
                public_instances.append(
                    {
                        "relative_center": round(
                            min(max((centre - facade_start) / facade_span, 0.0), 1.0),
                            6,
                        ),
                        "relative_width": round(instance["width"] / facade_span, 6),
                        "width": round(instance["width"], 4),
                        "sill_height": round(instance["sill_height"], 3),
                        "height": round(instance["height"], 3),
                        "frame_line_count": int(instance["frame_line_count"]),
                    }
                )
        profile = {
            "view": name,
            "side": side,
            "baseline": round(baseline, 3),
            "sill_height": round(sill_height, 3),
            "height": round(height, 3),
            "frame_line_count": count,
            "confidence": round(min(0.75 + 0.03 * count, 0.93), 3),
            "evidence": "repeated_vertical_frame_profile_in_named_elevation",
            "_frame_x_positions": sorted(
                {round(x, 4) for x, _, _, _ in verticals}
            ),
            "_facade_start": facade_start,
            "_facade_end": facade_end,
            "_instances": public_instances,
        }
        current = profiles.get(side)
        if current is None or profile["confidence"] > current["confidence"]:
            profiles[side] = profile
    return profiles


def _attach_window_elevation_profiles(
    candidates: list[dict[str, Any]],
    profiles: dict[str, dict[str, Any]],
    walls: list[dict[str, Any]],
    outline: dict[str, Any] | None = None,
) -> None:
    supported_thicknesses = sorted(
        wall["thickness"]
        for wall in walls
        if wall["confidence"] >= _AUTO_WALL_CONFIDENCE
    )
    host_thickness = (
        supported_thicknesses[len(supported_thicknesses) // 2]
        if supported_thicknesses
        else 0.10
    )
    if outline is not None:
        points = [tuple(point) for point in outline.get("points", [])]
        if points:
            xs = [point[0] for point in points]
            ys = [point[1] for point in points]
            side_geometry = {
                "bottom": (min(xs), max(xs), min(ys), False),
                "top": (min(xs), max(xs), max(ys), True),
                "right": (min(ys), max(ys), max(xs), False),
                "left": (min(ys), max(ys), min(xs), True),
            }
            reconciled: list[dict[str, Any]] = []
            sides_with_instances: set[str] = set()
            for side, profile in profiles.items():
                instances = profile.get("_instances", [])
                if not instances or side not in side_geometry:
                    continue
                sides_with_instances.add(side)
                axis_start, axis_end, coordinate, reverse = side_geometry[side]
                axis_span = axis_end - axis_start
                existing = [item for item in candidates if item["side"] == side]
                public_profile = {
                    key: value
                    for key, value in profile.items()
                    if not key.startswith("_")
                }
                for index, instance in enumerate(instances, start=1):
                    relative_center = float(instance["relative_center"])
                    if reverse:
                        relative_center = 1.0 - relative_center
                    centre = axis_start + relative_center * axis_span
                    width = float(instance["width"])
                    start_axis = max(axis_start, centre - width / 2.0)
                    end_axis = min(axis_end, centre + width / 2.0)
                    width = end_axis - start_axis
                    if side in {"bottom", "top"}:
                        start = (start_axis, coordinate)
                        end = (end_axis, coordinate)
                    else:
                        start = (coordinate, start_axis)
                        end = (coordinate, end_axis)
                    matched = min(
                        existing,
                        key=lambda item: abs(
                            (
                                (item["start"][0] + item["end"][0]) / 2.0
                                if side in {"bottom", "top"}
                                else (item["start"][1] + item["end"][1]) / 2.0
                            )
                            - centre
                        ),
                        default=None,
                    )
                    matched_center_error = None
                    if matched is not None:
                        matched_center = (
                            (matched["start"][0] + matched["end"][0]) / 2.0
                            if side in {"bottom", "top"}
                            else (matched["start"][1] + matched["end"][1]) / 2.0
                        )
                        matched_center_error = abs(matched_center - centre)
                        if matched_center_error > max(0.30, width * 0.45):
                            matched = None
                    plan_confidence = (
                        float(matched["confidence"]) if matched is not None else 0.0
                    )
                    elevation_confidence = float(profile["confidence"])
                    confidence = (
                        0.35 * plan_confidence + 0.65 * elevation_confidence
                        if matched is not None
                        else 0.90 * elevation_confidence
                    )
                    reconciled.append(
                        {
                            "name": f"CAD Elevation Window {side.title()} {index}",
                            "classification": "window",
                            "side": side,
                            "start": _round_point(start),
                            "end": _round_point(end),
                            "width": round(width, 4),
                            "confidence": round(min(confidence, 0.96), 3),
                            "evidence": (
                                "window_frame_position_mapped_from_named_elevation"
                            ),
                            "plan_confidence": (
                                round(plan_confidence, 3) if matched is not None else None
                            ),
                            "elevation_profile": public_profile,
                            "elevation_width_match": round(width, 4),
                            "elevation_width_error": (
                                round(abs(float(matched["width"]) - width), 4)
                                if matched is not None
                                else None
                            ),
                            "elevation_center_error": (
                                round(matched_center_error, 4)
                                if matched is not None
                                else None
                            ),
                            "sill_height": instance["sill_height"],
                            "height": instance["height"],
                            "host_wall_thickness": round(host_thickness, 4),
                            "generation_ready": True,
                            "review_reason": (
                                "A named elevation supplies the opening count, width, "
                                "height, sill, and normalized facade position."
                            ),
                        }
                    )
            if sides_with_instances:
                candidates[:] = [
                    item
                    for item in candidates
                    if item["side"] not in sides_with_instances
                ] + reconciled

    for candidate in candidates:
        if candidate.get("elevation_profile") is not None:
            continue
        profile = profiles.get(candidate["side"])
        if profile is None:
            continue
        positions = profile.get("_frame_x_positions", [])
        width_matches = sorted(
            (
                abs(abs(second - first) - candidate["width"]),
                abs(second - first),
            )
            for index, first in enumerate(positions)
            for second in positions[index + 1 :]
        )
        if not width_matches:
            continue
        width_error, matched_width = width_matches[0]
        width_tolerance = max(0.08, candidate["width"] * 0.12)
        if width_error > width_tolerance:
            continue
        width_confidence = max(0.0, 1.0 - width_error / width_tolerance)
        public_profile = {
            key: value
            for key, value in profile.items()
            if not key.startswith("_")
        }
        candidate["plan_confidence"] = candidate["confidence"]
        candidate["elevation_profile"] = public_profile
        candidate["elevation_width_match"] = round(matched_width, 4)
        candidate["elevation_width_error"] = round(width_error, 4)
        candidate["sill_height"] = profile["sill_height"]
        candidate["height"] = profile["height"]
        candidate["host_wall_thickness"] = round(host_thickness, 4)
        candidate["confidence"] = round(
            0.55 * candidate["plan_confidence"]
            + 0.25 * profile["confidence"]
            + 0.20 * width_confidence,
            3,
        )
        candidate["generation_ready"] = True
        candidate["review_reason"] = (
            "Plan frame evidence and a repeated vertical frame profile in the "
            f"{profile['view']} elevation support hosted generation; explicit user "
            "confirmation is still required."
        )


def _detect_room_candidates(
    walls: list[dict[str, Any]],
    outline: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Polygonize free space after conservatively closing door-sized wall gaps."""
    if outline is None:
        return [], None
    try:
        from shapely.geometry import LineString, Polygon
        from shapely.ops import unary_union
    except ImportError:
        return [], "Shapely is unavailable; room candidate extraction was skipped."

    footprint = Polygon(outline["points"])
    if not footprint.is_valid or footprint.area <= 1e-6:
        return [], None
    thicknesses = sorted(
        wall["thickness"]
        for wall in walls
        if wall["confidence"] >= _OUTLINE_WALL_CONFIDENCE
    )
    if not thicknesses:
        return [], None
    median_thickness = thicknesses[len(thicknesses) // 2]
    cluster_tolerance = max(0.08, min(median_thickness * 1.75, 0.30))
    barrier_width = max(0.05, median_thickness / 2.0 + 0.01)
    barriers = []
    for horizontal in (True, False):
        for cluster in _axis_wall_clusters(
            walls,
            horizontal=horizontal,
            coordinate_tolerance=cluster_tolerance,
        ):
            intervals = _merge_intervals(
                [entry["interval"] for entry in cluster["entries"]],
                tolerance=_MAX_ROOM_CLOSURE_GAP,
            )
            coordinate = cluster["coordinate"]
            for start, end in intervals:
                points = (
                    [(start, coordinate), (end, coordinate)]
                    if horizontal
                    else [(coordinate, start), (coordinate, end)]
                )
                barriers.append(
                    LineString(points).buffer(barrier_width, cap_style=3)
                )
    if not barriers:
        return [], None

    free_space = footprint.difference(unary_union(barriers))
    polygons = list(free_space.geoms) if hasattr(free_space, "geoms") else [free_space]
    candidates = []
    for polygon in sorted(polygons, key=lambda item: item.area, reverse=True):
        if polygon.geom_type != "Polygon" or polygon.area < 2.0 or polygon.interiors:
            continue
        simplified = polygon.simplify(0.015, preserve_topology=True)
        points = list(simplified.exterior.coords)[:-1]
        if len(points) < 3 or len(points) > 40:
            continue
        candidates.append(
            {
                "name": f"CAD Room Candidate {len(candidates) + 1}",
                "area": round(float(simplified.area), 3),
                "points": [_round_point((float(x), float(y))) for x, y in points],
                "confidence": 0.72,
                "evidence": "wall_barrier_polygonization",
                "generation_ready": True,
                "review_reason": (
                    "Door-sized gaps were temporarily closed for room segmentation; "
                    "room names and usage still require confirmation."
                ),
            }
        )
    return candidates[:20], None


def _merge_connected_collinear_segments(
    segments: list[dict[str, Any]],
    *,
    angle_tolerance_degrees: float = 2.0,
    perpendicular_tolerance: float = 0.03,
    endpoint_tolerance: float = 0.15,
) -> list[dict[str, Any]]:
    """Join drafting fragments that describe one continuous roof slope."""

    merged = [dict(segment) for segment in segments]
    changed = True
    while changed:
        changed = False
        for first_index, first in enumerate(merged):
            first_dx = first["end"][0] - first["start"][0]
            first_dy = first["end"][1] - first["start"][1]
            first_length = math.hypot(first_dx, first_dy)
            if first_length <= 1e-9:
                continue
            first_angle = math.degrees(math.atan2(first_dy, first_dx)) % 180.0
            for second_index in range(first_index + 1, len(merged)):
                second = merged[second_index]
                second_dx = second["end"][0] - second["start"][0]
                second_dy = second["end"][1] - second["start"][1]
                second_angle = math.degrees(math.atan2(second_dy, second_dx)) % 180.0
                angle_delta = abs(first_angle - second_angle)
                angle_delta = min(angle_delta, 180.0 - angle_delta)
                if angle_delta > angle_tolerance_degrees:
                    continue
                endpoints = (
                    first["start"],
                    first["end"],
                    second["start"],
                    second["end"],
                )
                if min(
                    _distance(point_a, point_b)
                    for point_a in endpoints[:2]
                    for point_b in endpoints[2:]
                ) > endpoint_tolerance:
                    continue
                perpendicular = max(
                    abs(
                        (point[0] - first["start"][0]) * first_dy
                        - (point[1] - first["start"][1]) * first_dx
                    )
                    / first_length
                    for point in endpoints[2:]
                )
                if perpendicular > perpendicular_tolerance:
                    continue
                start, end = max(
                    (
                        (point_a, point_b)
                        for index, point_a in enumerate(endpoints)
                        for point_b in endpoints[index + 1 :]
                    ),
                    key=lambda pair: _distance(pair[0], pair[1]),
                )
                merged[first_index] = {
                    "start": start,
                    "end": end,
                    "length": _distance(start, end),
                }
                del merged[second_index]
                changed = True
                break
            if changed:
                break
    return merged


def _roof_end_overhangs_from_elevations(
    top_level: list[Any],
    *,
    scale: float,
    wall_height: float,
    window_profiles: dict[str, dict[str, Any]],
    building_long_span: float | None,
) -> dict[str, float]:
    """Measure front/rear eave extensions from left and right elevations."""

    baselines = {
        str(profile.get("view", "")).casefold(): float(profile["baseline"])
        for profile in window_profiles.values()
        if profile.get("view") and profile.get("baseline") is not None
    }
    samples: list[tuple[float, float]] = []
    for insert in top_level:
        if insert.dxftype() != "INSERT":
            continue
        name = str(insert.dxf.name)
        side = _elevation_side(name)
        if side not in {"left", "right"}:
            continue
        baseline = baselines.get(name.casefold())
        if baseline is None:
            continue
        eave = baseline + wall_height
        horizontal: list[tuple[float, float, float]] = []
        for entity, _ in _expanded_entities([insert]):
            for start, end in _segments_from_entity(entity)[0]:
                start_m = (start[0] * scale, start[1] * scale)
                end_m = (end[0] * scale, end[1] * scale)
                if abs(start_m[1] - end_m[1]) > 0.015:
                    continue
                horizontal.append(
                    (
                        (start_m[1] + end_m[1]) / 2.0,
                        min(start_m[0], end_m[0]),
                        max(start_m[0], end_m[0]),
                    )
                )

        def widest_interval_at(height: float) -> tuple[float, float] | None:
            intervals = _merge_intervals(
                [
                    (start, end)
                    for coordinate, start, end in horizontal
                    if abs(coordinate - height) <= 0.06 and end - start >= 0.40
                ],
                tolerance=0.08,
            )
            return max(intervals, key=lambda item: item[1] - item[0], default=None)

        eave_segments = [
            (start, end)
            for coordinate, start, end in horizontal
            if abs(coordinate - eave) <= 0.06 and end - start >= 0.40
        ]
        wall_interval = widest_interval_at(baseline)
        if building_long_span is not None and eave_segments:
            eave_wall_candidate = min(
                eave_segments,
                key=lambda item: abs((item[1] - item[0]) - building_long_span),
            )
            if abs(
                (eave_wall_candidate[1] - eave_wall_candidate[0])
                - building_long_span
            ) <= max(0.35, building_long_span * 0.08):
                wall_interval = eave_wall_candidate
        roof_interval = widest_interval_at(eave)
        if wall_interval is None or roof_interval is None:
            continue
        low_extension = wall_interval[0] - roof_interval[0]
        high_extension = roof_interval[1] - wall_interval[1]
        if min(low_extension, high_extension) < -0.10:
            continue
        low_extension = max(low_extension, 0.0)
        high_extension = max(high_extension, 0.0)
        front, rear = (
            (low_extension, high_extension)
            if side == "right"
            else (high_extension, low_extension)
        )
        if max(front, rear) <= 5.0:
            samples.append((front, rear))
    if not samples:
        return {}
    return {
        "front": round(sum(item[0] for item in samples) / len(samples), 3),
        "rear": round(sum(item[1] for item in samples) / len(samples), 3),
    }


def _roof_candidate_from_elevations(
    top_level: list[Any],
    *,
    scale: float,
    window_profiles: dict[str, dict[str, Any]],
    outline: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Recognize a matching gable profile from at least two elevation views."""
    profiles = []
    for insert in top_level:
        if insert.dxftype() != "INSERT" or not _ELEVATION_VIEW_NAME.search(
            str(insert.dxf.name)
        ):
            continue
        segments = [
            (start, end)
            for entity, _ in _expanded_entities([insert])
            for start, end in _segments_from_entity(entity)[0]
        ]
        sloped = []
        for start, end in segments:
            dx = (end[0] - start[0]) * scale
            dy = (end[1] - start[1]) * scale
            length = math.hypot(dx, dy)
            angle = abs(math.degrees(math.atan2(dy, dx))) % 180.0
            if 0.80 <= length <= 4.0 and (
                20.0 <= angle <= 70.0 or 110.0 <= angle <= 160.0
            ):
                sloped.append(
                    {
                        "start": (start[0] * scale, start[1] * scale),
                        "end": (end[0] * scale, end[1] * scale),
                        "length": length,
                    }
                )
        sloped = _merge_connected_collinear_segments(sloped)
        view_profiles = []
        for index, first in enumerate(sloped):
            for second in sloped[index + 1 :]:
                endpoint_pairs = [
                    (first[first_key], second[second_key])
                    for first_key in ("start", "end")
                    for second_key in ("start", "end")
                ]
                peak_a, peak_b = min(
                    endpoint_pairs,
                    key=lambda pair: _distance(pair[0], pair[1]),
                )
                if _distance(peak_a, peak_b) > 0.12:
                    continue
                peak = ((peak_a[0] + peak_b[0]) / 2.0, (peak_a[1] + peak_b[1]) / 2.0)
                foot_a = (
                    first["end"]
                    if _distance(first["start"], peak_a) < _distance(first["end"], peak_a)
                    else first["start"]
                )
                foot_b = (
                    second["end"]
                    if _distance(second["start"], peak_b) < _distance(second["end"], peak_b)
                    else second["start"]
                )
                rise_a, rise_b = peak[1] - foot_a[1], peak[1] - foot_b[1]
                if min(rise_a, rise_b) < 0.45:
                    continue
                if (foot_a[0] - peak[0]) * (foot_b[0] - peak[0]) >= 0:
                    continue
                symmetry = min(rise_a, rise_b) / max(rise_a, rise_b)
                if symmetry < 0.80:
                    continue
                span = abs(foot_b[0] - foot_a[0])
                slope_degrees = math.degrees(
                    math.atan2((rise_a + rise_b) / 2.0, max(span / 2.0, 1e-9))
                )
                view_profiles.append(
                    {
                        "view": str(insert.dxf.name),
                        "rise": (rise_a + rise_b) / 2.0,
                        "peak_elevation_in_view": peak[1],
                        "eave_elevation_in_view": (foot_a[1] + foot_b[1]) / 2.0,
                        "span": span,
                        "slope_degrees": slope_degrees,
                        "symmetry": symmetry,
                    }
                )
        if view_profiles:
            profiles.append(
                max(view_profiles, key=lambda item: (item["rise"], item["span"]))
            )

    matching = []
    for profile in profiles:
        peers = [
            other
            for other in profiles
            if abs(other["rise"] - profile["rise"]) <= 0.20
        ]
        if len(peers) >= 2:
            matching = peers
            break
    if len(matching) < 2:
        return None
    rise = sum(profile["rise"] for profile in matching) / len(matching)
    slope_degrees = sum(profile["slope_degrees"] for profile in matching) / len(matching)
    baselines = {
        str(profile.get("view", "")).casefold(): float(profile["baseline"])
        for profile in window_profiles.values()
        if profile.get("view") and profile.get("baseline") is not None
    }
    wall_height_samples = [
        profile["eave_elevation_in_view"] - baselines[profile["view"].casefold()]
        for profile in matching
        if profile["view"].casefold() in baselines
        and profile["eave_elevation_in_view"]
        > baselines[profile["view"].casefold()]
    ]
    wall_height = (
        sum(wall_height_samples) / len(wall_height_samples)
        if wall_height_samples
        else 3.0
    )
    end_overhangs = _roof_end_overhangs_from_elevations(
        top_level,
        scale=scale,
        wall_height=wall_height,
        window_profiles=window_profiles,
        building_long_span=(
            max(
                max(point[0] for point in outline["points"])
                - min(point[0] for point in outline["points"]),
                max(point[1] for point in outline["points"])
                - min(point[1] for point in outline["points"]),
            )
            if outline is not None
            else None
        ),
    )
    return {
        "classification": "gable",
        "ridge_direction": "long",
        "rise": round(rise, 3),
        "slope_degrees": round(slope_degrees, 1),
        "wall_height": round(wall_height, 3),
        "roof_span": round(
            sum(profile["span"] for profile in matching) / len(matching), 3
        ),
        "end_overhangs": end_overhangs,
        "confidence": round(min(0.82 + 0.03 * (len(matching) - 2), 0.91), 3),
        "evidence": "matching_symmetric_gables_in_elevation_views",
        "elevation_profiles": [
            {
                "view": profile["view"],
                "rise": round(profile["rise"], 3),
                "span": round(profile["span"], 3),
                "symmetry": round(profile["symmetry"], 3),
            }
            for profile in matching
        ],
        "generation_ready": True,
        "review_reason": (
            "The main gable profile is supported by matching elevations. Secondary "
            "roof volumes still require visual review."
        ),
    }


def _round_point(point: tuple[float, float]) -> list[float]:
    return [round(point[0], 4), round(point[1], 4)]


def read_dxf(path: Path) -> tuple[Any, list[str]]:
    """Open a reference, including LibreDWG files with doubled CRLFs."""
    try:
        import ezdxf
    except ImportError as exc:
        raise RuntimeError("ezdxf is required to analyze CAD references") from exc

    recovery_warnings: list[str] = []
    try:
        document = ezdxf.readfile(path)
    except (OSError, ezdxf.DXFError):
        from ezdxf import recover

        payload = path.read_bytes()
        doubled_newlines = payload.count(b"\r\r\n")
        if doubled_newlines:
            payload = payload.replace(b"\r\r\n", b"\r\n")
        document, auditor = recover.read(io.BytesIO(payload))
        recovery_warnings.append(
            "DXF required recovery parsing; "
            f"normalized {doubled_newlines} doubled CRLF sequences and applied "
            f"{len(auditor.fixes)} ezdxf fixes."
        )
    return document, recovery_warnings


def analyze_dxf(
    path: Path,
    *,
    plan_view_names: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Extract a bounded, metre-based plan summary for an ARC generation agent."""
    document, recovery_warnings = read_dxf(path)
    modelspace = document.modelspace()
    top_level = list(modelspace)
    requested_plan_names = {
        str(name).strip().casefold()
        for name in (plan_view_names or [])
        if str(name).strip()
    }
    if requested_plan_names:
        plan_inserts = [
            entity
            for entity in top_level
            if entity.dxftype() == "INSERT"
            and str(entity.dxf.name).strip().casefold() in requested_plan_names
        ]
    else:
        plan_inserts = [
            entity
            for entity in top_level
            if entity.dxftype() == "INSERT"
            and _PLAN_VIEW_NAME.search(str(entity.dxf.name))
            and not _ELEVATION_VIEW_NAME.search(str(entity.dxf.name))
        ]
    geometry_roots = plan_inserts or top_level
    entity_counts = Counter(entity.dxftype() for entity in top_level)
    layer_counts = Counter(
        str(getattr(entity.dxf, "layer", "0") or "0") for entity in top_level
    )
    raw_segments: list[dict[str, Any]] = []
    raw_polygons: list[dict[str, Any]] = []
    raw_arcs: list[dict[str, Any]] = []
    expanded_count = 0
    truncated = False
    for entity, layer in _expanded_entities(geometry_roots):
        expanded_count += 1
        if expanded_count > _MAX_ENTITIES:
            truncated = True
            break
        segments, polygon = _segments_from_entity(entity)
        handle = str(getattr(entity.dxf, "handle", "") or "")
        if entity.dxftype() == "ARC":
            raw_arcs.append(
                {
                    "center": _xy(entity.dxf.center),
                    "radius": float(entity.dxf.radius),
                    "start_angle": float(entity.dxf.start_angle),
                    "end_angle": float(entity.dxf.end_angle),
                    "layer": layer,
                    "source_handles": [handle] if handle else [],
                }
            )
        for start, end in segments:
            if _distance(start, end) > 1e-9:
                raw_segments.append(
                    {
                        "start": start,
                        "end": end,
                        "layer": layer,
                        "source_handles": [handle] if handle else [],
                    }
                )
        if polygon is not None:
            raw_polygons.append(
                {
                    "points": polygon,
                    "layer": layer,
                    "source_handles": [handle] if handle else [],
                }
            )

    inserts: list[dict[str, Any]] = []
    texts: list[dict[str, Any]] = []
    for entity in top_level:
        kind = entity.dxftype()
        layer = str(getattr(entity.dxf, "layer", "0") or "0")
        if kind == "INSERT" and len(inserts) < 100:
            name = str(entity.dxf.name)
            position = _xy(entity.dxf.insert)
            category = (
                "door"
                if _DOOR_NAME.search(name) or _DOOR_NAME.search(layer)
                else "window"
                if _WINDOW_NAME.search(name) or _WINDOW_NAME.search(layer)
                else "plan_view"
                if _PLAN_VIEW_NAME.search(name) and not _ELEVATION_VIEW_NAME.search(name)
                else "elevation_view"
                if _ELEVATION_VIEW_NAME.search(name)
                else "other"
            )
            inserts.append(
                {"name": name, "layer": layer, "position": position, "category": category}
            )
        elif kind in {"TEXT", "MTEXT"} and len(texts) < 40:
            content = (
                entity.plain_text() if kind == "MTEXT" else str(entity.dxf.text)
            )
            insertion = _xy(entity.dxf.insert)
            texts.append({"text": content[:160], "layer": layer, "position": insertion})

    points = [
        point
        for segment in raw_segments
        for point in (segment["start"], segment["end"])
    ]
    if not points:
        raise ValueError("DXF modelspace contains no supported LINE or 2D POLYLINE geometry")
    min_x = min(point[0] for point in points)
    min_y = min(point[1] for point in points)
    max_x = max(point[0] for point in points)
    max_y = max(point[1] for point in points)
    source_span = max(max_x - min_x, max_y - min_y)
    unit_name, scale, inferred = _unit_info(document, source_span)
    origin_m = (min_x * scale, min_y * scale)

    def local(point: tuple[float, float]) -> tuple[float, float]:
        return point[0] * scale - origin_m[0], point[1] * scale - origin_m[1]

    segments = [
        {
            "start": local(item["start"]),
            "end": local(item["end"]),
            "layer": item["layer"],
            "source_handles": item["source_handles"],
        }
        for item in raw_segments
    ]
    arcs = [
        {
            **item,
            "center": local(item["center"]),
            "radius": item["radius"] * scale,
        }
        for item in raw_arcs
    ]
    walls = _detect_double_line_walls(segments)
    polygon_candidates: list[dict[str, Any]] = []
    for polygon in raw_polygons:
        local_points = [local(point) for point in polygon["points"]]
        area = abs(_signed_area(local_points))
        if area < 0.25:
            continue
        if len(local_points) > 80:
            step = math.ceil(len(local_points) / 80)
            local_points = local_points[::step]
        polygon_candidates.append(
            {
                "layer": polygon["layer"],
                "area": round(area, 4),
                "raw_points": local_points,
                "source_handles": polygon["source_handles"],
            }
        )
    drawing_width = (max_x - min_x) * scale
    drawing_height = (max_y - min_y) * scale
    polygons = [
        _score_outline(
            polygon,
            drawing_width=drawing_width,
            drawing_height=drawing_height,
        )
        for polygon in polygon_candidates
    ]
    polygons.sort(
        key=lambda item: (item["outline_eligible"], item["outline_confidence"], item["area"]),
        reverse=True,
    )
    outline = next((item for item in polygons if item["outline_eligible"]), None)
    opening_candidates: list[dict[str, Any]] = []
    if outline is None:
        outline, opening_candidates = _recover_wall_network_outline(
            walls,
            drawing_width=drawing_width,
            drawing_height=drawing_height,
        )
    door_candidates = _detect_door_candidates(arcs, walls)
    _prepare_door_generation_candidates(door_candidates, walls)
    window_candidates = _detect_window_candidates(opening_candidates, segments)
    window_elevation_profiles = _window_profiles_from_elevations(
        top_level,
        scale=scale,
    )
    _attach_window_elevation_profiles(
        window_candidates,
        window_elevation_profiles,
        walls,
        outline,
    )
    room_candidates, room_warning = _detect_room_candidates(walls, outline)
    roof_candidate = _roof_candidate_from_elevations(
        top_level,
        scale=scale,
        window_profiles=window_elevation_profiles,
        outline=outline,
    )
    measured_wall_height = (
        float(roof_candidate.get("wall_height", 3.0))
        if roof_candidate is not None
        else 3.0
    )
    storey_height = (
        measured_wall_height if 1.80 <= measured_wall_height <= 6.00 else 3.0
    )

    wall_items = [
        {
            **wall,
            "start": _round_point(wall["start"]),
            "end": _round_point(wall["end"]),
            "length": round(wall["length"], 4),
            "thickness": round(wall["thickness"], 4),
        }
        for wall in walls
    ]
    block_items = [
        {**item, "position": _round_point(local(item["position"]))}
        for item in inserts
    ]
    text_items = [
        {**item, "position": _round_point(local(item["position"]))}
        for item in texts
    ]
    warnings: list[str] = list(recovery_warnings)
    if plan_inserts:
        selection_source = "vision-classified" if requested_plan_names else "explicit"
        warnings.append(
            f"Selected {selection_source} plan block(s) for geometry recognition and excluded "
            "other top-level drawing views: "
            + ", ".join(str(entity.dxf.name) for entity in plan_inserts)
            + "."
        )
    elif requested_plan_names:
        warnings.append(
            "The vision-selected plan block names were absent from modelspace; "
            "geometry recognition used the complete drawing as a conservative fallback."
        )
    if inferred:
        warnings.append(
            "DXF $INSUNITS is missing or unsupported; drawing units were inferred from extents."
        )
    if truncated:
        warnings.append(f"Expanded entity scan was capped at {_MAX_ENTITIES} entities.")
    if not wall_items:
        warnings.append(
            "No double-line wall pairs were recognized; layer mapping or manual geometry may be required."
        )
    elif not any(wall["confidence"] >= _AUTO_WALL_CONFIDENCE for wall in wall_items):
        warnings.append(
            "Wall candidates were found, but none reached the automatic-generation confidence threshold."
        )
    if len(walls) >= _MAX_WALLS:
        warnings.append(f"Wall candidates were capped at {_MAX_WALLS}.")
    if polygons and outline is None:
        warnings.append(
            "Closed CAD shapes were found, but none had sufficient area, span, and topology confidence to be used as the building outline."
        )
    if outline is not None and outline.get("evidence") == "wall_network_envelope":
        warnings.append(
            "The building outline was derived from four supported perimeter wall axes; "
            "review the envelope and classify its opening gaps before detailed design."
        )
    if door_candidates:
        ready_doors = sum(
            bool(candidate["generation_ready"])
            for candidate in door_candidates
        )
        warnings.append(
            f"Recognized {len(door_candidates)} door-swing candidate(s) from CAD arcs "
            f"and matching wall gaps; {ready_doors} may be explicitly adopted with "
            "application-generated host bridges and a reviewable 2.1 m height default."
        )
    if window_candidates:
        ready_windows = sum(
            bool(candidate["generation_ready"])
            for candidate in window_candidates
        )
        warnings.append(
            f"Recognized {len(window_candidates)} perimeter window candidate(s) from "
            f"frame runs and jamb lines; {ready_windows} also have matching named-"
            "elevation height profiles and may be explicitly adopted as derived geometry."
        )
    if room_candidates:
        warnings.append(
            f"Derived {len(room_candidates)} room candidate(s) by closing door-sized "
            "wall gaps for polygonization; names and usage require review."
        )
    if room_warning:
        warnings.append(room_warning)
    if roof_candidate is not None:
        warnings.append(
            "Derived a main gable-roof candidate from matching elevation profiles; "
            "secondary roof volumes and overhangs require review."
        )

    perimeter_wall_ids = {
        id(wall)
        for wall in wall_items
        if _wall_follows_outline(wall, outline)
    }
    suggested_wall_items = [
        wall
        for wall in wall_items
        if wall["confidence"] >= _AUTO_WALL_CONFIDENCE
        and id(wall) not in perimeter_wall_ids
    ]
    suggested_components = [
        {
            "kind": "wall_path",
            "name": f"CAD Wall {index + 1}",
            "level": "L1",
            "points": [
                {"kind": "xy", "x": wall["start"][0], "y": wall["start"][1]},
                {"kind": "xy", "x": wall["end"][0], "y": wall["end"][1]},
            ],
            "thickness": wall["thickness"],
            "height": round(storey_height, 3),
            "alignment": "centered",
        }
        for index, wall in enumerate(suggested_wall_items)
    ]
    boundaries = []
    if outline is not None:
        boundaries.append(
            {
                "kind": "polygon",
                "name": "cad_outline",
                "points": [
                    {"kind": "xy", "x": point[0], "y": point[1]}
                    for point in outline["points"]
                ],
            }
        )

    derived_boundaries = [
        {
            "kind": "polygon",
            "name": f"cad_room_{index + 1}",
            "points": [
                {"kind": "xy", "x": point[0], "y": point[1]}
                for point in room["points"]
            ],
        }
        for index, room in enumerate(room_candidates)
        if room["generation_ready"]
    ]
    derived_components = [
        {
            "kind": "space",
            "name": room["name"],
            "boundary": f"cad_room_{index + 1}",
            "level": "L1",
            "height": round(storey_height, 3),
            "predefined_type": "INTERNAL",
            "boundary_mode": "boundary",
        }
        for index, room in enumerate(room_candidates)
        if room["generation_ready"]
    ]
    exterior_shell_name = "CAD Exterior Shell"
    shell_thicknesses = sorted(
        wall["thickness"]
        for wall in wall_items
        if id(wall) in perimeter_wall_ids
        and wall["confidence"] >= _OUTLINE_WALL_CONFIDENCE
    )
    shell_thickness = (
        shell_thicknesses[len(shell_thicknesses) // 2]
        if shell_thicknesses
        else 0.10
    )
    roof_boundary_name = "cad_outline"
    if roof_candidate is not None and outline is not None:
        xs = [point[0] for point in outline["points"]]
        ys = [point[1] for point in outline["points"]]
        x_span = max(xs) - min(xs)
        y_span = max(ys) - min(ys)
        gable_overhang = max(
            (float(roof_candidate.get("roof_span", min(x_span, y_span))) - min(x_span, y_span))
            / 2.0,
            0.0,
        )
        end_overhangs = roof_candidate.get("end_overhangs", {})
        front_overhang = max(float(end_overhangs.get("front", 0.0)), 0.0)
        rear_overhang = max(float(end_overhangs.get("rear", 0.0)), 0.0)
        if max(gable_overhang, front_overhang, rear_overhang) > 0.05:
            if x_span <= y_span:
                roof_points = [
                    (min(xs) - gable_overhang, min(ys) - front_overhang),
                    (max(xs) + gable_overhang, min(ys) - front_overhang),
                    (max(xs) + gable_overhang, max(ys) + rear_overhang),
                    (min(xs) - gable_overhang, max(ys) + rear_overhang),
                ]
            else:
                roof_points = [
                    (min(xs) - front_overhang, min(ys) - gable_overhang),
                    (max(xs) + rear_overhang, min(ys) - gable_overhang),
                    (max(xs) + rear_overhang, max(ys) + gable_overhang),
                    (min(xs) - front_overhang, max(ys) + gable_overhang),
                ]
            roof_boundary_name = "cad_roof_outline"
            derived_boundaries.append(
                {
                    "kind": "polygon",
                    "name": roof_boundary_name,
                    "points": [
                        {"kind": "xy", "x": round(x, 4), "y": round(y, 4)}
                        for x, y in roof_points
                    ],
                }
            )
            roof_candidate["overhangs"] = {
                "gable_each_side": round(gable_overhang, 3),
                "front": round(front_overhang, 3),
                "rear": round(rear_overhang, 3),
            }
    if outline is not None:
        derived_components.extend(
            [
                {
                    "kind": "wall_path",
                    "name": exterior_shell_name,
                    "level": "L1",
                    "points": [
                        {"kind": "xy", "x": point[0], "y": point[1]}
                        for point in outline["points"]
                    ],
                    "closed": True,
                    "thickness": round(shell_thickness, 4),
                    "height": round(storey_height, 3),
                    "boundary": "cad_outline",
                    "alignment": "inside",
                },
                {
                    "kind": "slab",
                    "name": "CAD Ground Slab",
                    "boundary": "cad_outline",
                    "level": "L1",
                    "thickness": 0.20,
                    "base_offset": -0.20,
                    "ifc_class": "IfcSlab",
                },
            ]
        )
    if roof_candidate is not None and outline is not None:
        derived_components.append(
            {
                "kind": "roof",
                "name": "CAD Main Roof Candidate",
                "boundary": roof_boundary_name,
                "level": "L1",
                "base_offset": round(storey_height, 3),
                "thickness": 0.25,
                "roof_type": roof_candidate["classification"],
                "ridge_direction": roof_candidate["ridge_direction"],
                "rise": roof_candidate["rise"],
                "include_gable_walls": True,
                "gable_wall_thickness": round(shell_thickness, 4),
                "gable_wall_boundary": "cad_outline",
            }
        )
    for index, door in enumerate(door_candidates, start=1):
        if not door["generation_ready"]:
            continue
        host_name = f"CAD Door Host {index}"
        derived_components.extend(
            [
                {
                    "kind": "wall_path",
                    "name": host_name,
                    "level": "L1",
                    "points": [
                        {
                            "kind": "xy",
                            "x": door["host_start"][0],
                            "y": door["host_start"][1],
                        },
                        {
                            "kind": "xy",
                            "x": door["host_end"][0],
                            "y": door["host_end"][1],
                        },
                    ],
                    "thickness": door["host_wall_thickness"],
                    "height": round(storey_height, 3),
                    "alignment": "centered",
                },
                {
                    "kind": "door",
                    "name": door["name"],
                    "level": "L1",
                    "host": host_name,
                    "distance_from_start": door["distance_from_host_start"],
                    "width": door["width"],
                    "height": door["height"],
                    "sill_height": 0.0,
                },
            ]
        )
    for index, window in enumerate(window_candidates, start=1):
        if not window["generation_ready"] or outline is None:
            continue
        xs = [point[0] for point in outline["points"]]
        ys = [point[1] for point in outline["points"]]
        centre_x = (window["start"][0] + window["end"][0]) / 2.0
        centre_y = (window["start"][1] + window["end"][1]) / 2.0
        distances = {
            "bottom": centre_x - min(xs),
            "right": centre_y - min(ys),
            "top": max(xs) - centre_x,
            "left": max(ys) - centre_y,
        }
        derived_components.append(
            {
                "kind": "window",
                "name": window["name"],
                "level": "L1",
                "host": exterior_shell_name,
                "host_side": {
                    "bottom": "south",
                    "right": "east",
                    "top": "north",
                    "left": "west",
                }[window["side"]],
                "distance_from_start": round(distances[window["side"]], 6),
                "width": window["width"],
                "height": window["height"],
                "sill_height": window["sill_height"],
            }
        )

    review_required = []
    if outline is None:
        review_required.append("building_outline")
    elif outline.get("evidence") == "wall_network_envelope":
        review_required.append("building_outline_confirmation")
    if not any(item["category"] == "door" for item in block_items):
        review_required.append("doors")
    if not any(item["category"] == "window" for item in block_items):
        review_required.append("windows")
    review_required.extend(["roof", "spaces"])

    return {
        "format": "DXF",
        "dxf_version": document.dxfversion,
        "units": unit_name,
        "unit_scale_to_metres": scale,
        "unit_inferred": inferred,
        "cad_origin_in_source_metres": [round(origin_m[0], 6), round(origin_m[1], 6)],
        "bounds_metres": {
            "min": [0.0, 0.0],
            "max": [round((max_x - min_x) * scale, 4), round((max_y - min_y) * scale, 4)],
        },
        "generation_defaults": {
            "length": max(round((max_x - min_x) * scale, 4), 0.1),
            "width": max(round((max_y - min_y) * scale, 4), 0.1),
            "storeys": 1,
            "storey_height": round(storey_height, 3),
        },
        "entity_counts": dict(entity_counts.most_common(30)),
        "selected_plan_views": [str(entity.dxf.name) for entity in plan_inserts],
        "layers": [
            {"name": layer, "entities": count, "wall_hint": bool(_WALL_LAYER.search(layer))}
            for layer, count in layer_counts.most_common(40)
        ],
        "recognized": {
            "wall_candidates": wall_items,
            "closed_polygons": polygons[:12],
            "building_outline": outline,
            "opening_candidates": opening_candidates,
            "door_candidates": door_candidates,
            "window_candidates": window_candidates,
            "window_elevation_profiles": {
                side: {
                    key: value
                    for key, value in profile.items()
                    if not key.startswith("_")
                }
                for side, profile in window_elevation_profiles.items()
            },
            "room_candidates": room_candidates,
            "roof_candidate": roof_candidate,
            "shell_closure": {
                "generation_ready": outline is not None,
                "closed_exterior_wall_path": outline is not None,
                "ground_slab": outline is not None,
                "gable_end_walls": roof_candidate is not None and outline is not None,
                "evidence": "closed_outline_with_hosted_openings",
            },
            "block_references": block_items,
            "texts": text_items,
        },
        "suggested_layout": {
            "levels": [
                {"name": "L1", "elevation": 0.0, "height": round(storey_height, 3)}
            ],
            "boundaries": boundaries,
            "components": suggested_components,
        },
        "derived_layout": {
            "boundaries": derived_boundaries,
            "components": derived_components,
            "requires_explicit_confirmation": True,
        },
        "generation_policy": {
            "mode": "reference_only",
            "allow_inferred_geometry": False,
            "minimum_auto_confidence": _AUTO_WALL_CONFIDENCE,
            "review_required": review_required,
        },
        "confidence": {
            "units": 0.55 if inferred else 0.98,
            "wall_detection": round(
                max((wall["confidence"] for wall in wall_items), default=0.0), 3
            ),
            "building_outline": (
                outline["outline_confidence"] if outline is not None else 0.0
            ),
            "door_detection": round(
                max(
                    (candidate["confidence"] for candidate in door_candidates),
                    default=0.0,
                ),
                3,
            ),
            "window_detection": round(
                max(
                    (candidate["confidence"] for candidate in window_candidates),
                    default=0.0,
                ),
                3,
            ),
            "room_detection": 0.72 if room_candidates else 0.0,
            "roof_detection": (
                roof_candidate["confidence"] if roof_candidate is not None else 0.0
            ),
        },
        "warnings": warnings,
    }
