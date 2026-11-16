from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .furniture import (
    FurnitureType,
    build_furniture_mesh,
    get_furniture_definition,
)


COORDINATE_CONTRACT = {
    "units": "metres",
    "handedness": "right-handed",
    "x_axis": "building length / project east",
    "y_axis": "building width / project north",
    "z_axis": "up",
    "origin": "south-west footprint corner at ground datum",
    "placement_hierarchy": "site -> building -> storey -> element",
}


class _SpecModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AppearanceSpec(_SpecModel):
    """Portable surface appearance and material metadata for generated products."""

    name: str | None = None
    color: tuple[float, float, float] = (0.8, 0.8, 0.8)
    transparency: float = Field(default=0.0, ge=0.0, le=1.0)
    material: str | None = None

    @model_validator(mode="after")
    def validate_color(self) -> AppearanceSpec:
        if any(channel < 0.0 or channel > 1.0 for channel in self.color):
            raise ValueError("appearance color channels must be between 0 and 1")
        return self


class _ComponentSpec(_SpecModel):
    appearance: AppearanceSpec | None = None


class XYPointSpec(_SpecModel):
    """A point in the fixed building-local XY frame, in metres."""

    kind: Literal["xy"] = "xy"
    x: float
    y: float


class GridPointSpec(_SpecModel):
    """A point resolved from a named X/Y grid intersection and optional offsets."""

    kind: Literal["grid"]
    x_axis: str
    y_axis: str
    offset_x: float = 0.0
    offset_y: float = 0.0


PlanPointSpec = Annotated[XYPointSpec | GridPointSpec, Field(discriminator="kind")]


class LevelSpec(_SpecModel):
    name: str
    elevation: float
    height: float = Field(gt=0)


class GridAxisSpec(_SpecModel):
    name: str
    coordinate: float


class GridSystemSpec(_SpecModel):
    x_axes: list[GridAxisSpec] = Field(default_factory=list)
    y_axes: list[GridAxisSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_axes(self) -> GridSystemSpec:
        for direction, axes in (("x", self.x_axes), ("y", self.y_axes)):
            names = [axis.name.strip() for axis in axes]
            if any(not name for name in names):
                raise ValueError(f"{direction}_axes names cannot be empty")
            if len(names) != len(set(names)):
                raise ValueError(f"{direction}_axes names must be unique")
        return self


class RectangleBoundarySpec(_SpecModel):
    """A named rectangle; omitted dimensions use the tool's model length and width."""

    kind: Literal["rectangle"] = "rectangle"
    name: str = "main"
    origin: tuple[float, float] = (0.0, 0.0)
    length: float | None = Field(default=None, gt=0)
    width: float | None = Field(default=None, gt=0)
    rotation_degrees: float = 0.0


class PolygonBoundarySpec(_SpecModel):
    """A named polygon in the building-local frame or at named grid intersections."""

    kind: Literal["polygon"]
    name: str
    points: list[PlanPointSpec] = Field(min_length=3)


BoundarySpec = Annotated[
    RectangleBoundarySpec | PolygonBoundarySpec,
    Field(discriminator="kind"),
]


class ShellComponentSpec(_ComponentSpec):
    """Perimeter walls and/or a slab derived from one named boundary."""

    kind: Literal["shell"]
    name: str = "Shell"
    boundary: str = "main"
    level: str = "L1"
    include_walls: bool = True
    include_slab: bool = True
    wall_thickness: float | None = Field(default=None, gt=0)
    slab_thickness: float | None = Field(default=None, gt=0)
    wall_height: float | None = Field(default=None, gt=0)
    base_offset: float = 0.0


class GridIntersectionSpec(_SpecModel):
    x_axis: str
    y_axis: str
    offset_x: float = 0.0
    offset_y: float = 0.0


class ColumnSetComponentSpec(_ComponentSpec):
    """Columns derived from boundary vertices, grid intersections, or explicit points."""

    kind: Literal["column_set"]
    name: str = "Column"
    level: str = "L1"
    placement: Literal["boundary_vertices", "grid_intersections", "points"]
    boundary: str = "main"
    grid_intersections: list[GridIntersectionSpec] = Field(default_factory=list)
    points: list[PlanPointSpec] = Field(default_factory=list)
    section_width: float = Field(default=0.4, gt=0)
    section_depth: float = Field(default=0.4, gt=0)
    height: float | None = Field(default=None, gt=0)
    top_level: str | None = None
    base_offset: float = 0.0
    alignment: Literal["inside", "centered"] = "inside"
    ifc_class: str = "IfcColumn"

    @model_validator(mode="after")
    def validate_placement_inputs(self) -> ColumnSetComponentSpec:
        if self.placement == "grid_intersections" and not self.grid_intersections:
            raise ValueError("grid_intersections placement requires grid_intersections")
        if self.placement == "points" and not self.points:
            raise ValueError("points placement requires points")
        return self


class WallPathComponentSpec(_ComponentSpec):
    """A connected wall path. Coordinates are resolved in the building-local frame."""

    kind: Literal["wall_path"]
    name: str = "Wall"
    level: str = "L1"
    points: list[PlanPointSpec] = Field(min_length=2)
    closed: bool = False
    thickness: float = Field(default=0.2, gt=0)
    height: float | None = Field(default=None, gt=0)
    base_offset: float = 0.0
    ifc_class: str = "IfcWall"
    boundary: str = "main"
    alignment: Literal["auto", "inside", "centered"] = "auto"


class SlabComponentSpec(_ComponentSpec):
    """A slab extruded from a named closed boundary."""

    kind: Literal["slab"]
    name: str = "Slab"
    boundary: str = "main"
    level: str = "L1"
    thickness: float = Field(default=0.2, gt=0)
    base_offset: float = 0.0
    ifc_class: str = "IfcSlab"


class BeamPathComponentSpec(_ComponentSpec):
    """Beams following a point path, normally resolved from a structural grid."""

    kind: Literal["beam_path"]
    name: str = "Beam"
    level: str = "L1"
    points: list[PlanPointSpec] = Field(min_length=2)
    closed: bool = False
    section_width: float = Field(default=0.3, gt=0)
    section_height: float = Field(default=0.5, gt=0)
    centreline_height: float | None = None
    ifc_class: str = "IfcBeam"


class LinearRouteComponentSpec(_ComponentSpec):
    """A connected MEP or generic linear route at one level-relative elevation."""

    kind: Literal["linear_route"]
    name: str = "Route"
    level: str = "L1"
    points: list[PlanPointSpec] = Field(min_length=2)
    elevation: float | None = None
    cross_section_width: float = Field(default=0.2, gt=0)
    cross_section_height: float = Field(default=0.2, gt=0)
    ifc_class: str = "IfcBuildingElementProxy"


class AreaComponentSpec(_ComponentSpec):
    """Generic boundary extrusion for footings, coverings, plates, and similar elements."""

    kind: Literal["area"]
    name: str
    boundary: str = "main"
    level: str = "L1"
    thickness: float = Field(gt=0)
    base_offset: float = 0.0
    ifc_class: str = "IfcBuildingElementProxy"
    predefined_type: str | None = None


class RoofComponentSpec(_ComponentSpec):
    """A deterministic roof with an optional separate enclosure boundary."""

    kind: Literal["roof"]
    name: str = "Roof"
    boundary: str = "main"
    level: str = "L1"
    thickness: float = Field(default=0.25, gt=0)
    base_offset: float = 0.0
    predefined_type: str = "FLAT_ROOF"
    roof_type: Literal["flat", "shed", "gable", "hip"] = "flat"
    ridge_direction: Literal["long", "short", "x", "y"] = "long"
    slope_direction: Literal["x+", "x-", "y+", "y-"] = "y+"
    rise: float | None = Field(default=None, gt=0)
    slope_degrees: float = Field(default=30.0, gt=0, lt=89)
    include_gable_walls: bool = True
    gable_wall_thickness: float = Field(default=0.2, gt=0)
    gable_wall_boundary: str | None = None


class CurtainWallComponentSpec(_ComponentSpec):
    """A glazed wall path with deterministic panel-like geometry."""

    kind: Literal["curtain_wall"]
    name: str = "Curtain Wall"
    level: str = "L1"
    points: list[PlanPointSpec] = Field(min_length=2)
    closed: bool = False
    thickness: float = Field(default=0.08, gt=0)
    height: float | None = Field(default=None, gt=0)
    base_offset: float = 0.0


class DoorComponentSpec(_ComponentSpec):
    """A hosted door and its opening, resolved along a named generated wall."""

    kind: Literal["door"]
    name: str
    level: str = "L1"
    host: str
    host_segment: int | None = Field(default=None, ge=1)
    host_side: Literal["south", "east", "north", "west"] | None = None
    distance_from_start: float = Field(gt=0)
    width: float = Field(default=0.9, gt=0)
    height: float = Field(default=2.1, gt=0)
    sill_height: float = Field(default=0.0, ge=0)
    panel_thickness: float = Field(default=0.05, gt=0)
    opening_clearance: float = Field(default=0.02, ge=0)
    operation_type: str = "SINGLE_SWING_LEFT"


class WindowComponentSpec(_ComponentSpec):
    """A hosted window and its opening, resolved along a named generated wall."""

    kind: Literal["window"]
    name: str
    level: str = "L1"
    host: str
    host_segment: int | None = Field(default=None, ge=1)
    host_side: Literal["south", "east", "north", "west"] | None = None
    distance_from_start: float = Field(gt=0)
    width: float = Field(default=1.2, gt=0)
    height: float = Field(default=1.2, gt=0)
    sill_height: float = Field(default=0.9, ge=0)
    frame_depth: float = Field(default=0.08, gt=0)
    opening_clearance: float = Field(default=0.02, ge=0)
    partitioning_type: str = "SINGLE_PANEL"


class OpeningComponentSpec(_ComponentSpec):
    """An unfilled hosted wall opening such as an archway or service penetration."""

    kind: Literal["opening"]
    name: str
    level: str = "L1"
    host: str
    host_segment: int | None = Field(default=None, ge=1)
    host_side: Literal["south", "east", "north", "west"] | None = None
    distance_from_start: float = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    sill_height: float = Field(default=0.0, ge=0)
    opening_clearance: float = Field(default=0.02, ge=0)


class StairComponentSpec(_ComponentSpec):
    """A straight stair with a stepped flight and optional top landing."""

    kind: Literal["stair"]
    name: str = "Stair"
    level: str = "L1"
    start: PlanPointSpec
    end: PlanPointSpec
    top_level: str | None = None
    rise: float | None = Field(default=None, gt=0)
    width: float = Field(default=0.9, gt=0)
    risers: int = Field(default=16, ge=2, le=100)
    base_offset: float = 0.0
    landing_length: float = Field(default=0.0, ge=0)
    landing_thickness: float = Field(default=0.2, gt=0)

    @model_validator(mode="after")
    def validate_stair_rise(self) -> StairComponentSpec:
        if self.top_level is None and self.rise is None:
            raise ValueError("stair requires top_level or rise")
        return self


class RampComponentSpec(_ComponentSpec):
    """A straight sloped ramp flight between two plan points."""

    kind: Literal["ramp"]
    name: str = "Ramp"
    level: str = "L1"
    start: PlanPointSpec
    end: PlanPointSpec
    top_level: str | None = None
    rise: float | None = Field(default=None, gt=0)
    width: float = Field(default=1.2, gt=0)
    thickness: float = Field(default=0.2, gt=0)
    base_offset: float = 0.0

    @model_validator(mode="after")
    def validate_ramp_rise(self) -> RampComponentSpec:
        if self.top_level is None and self.rise is None:
            raise ValueError("ramp requires top_level or rise")
        return self


class RailingComponentSpec(_ComponentSpec):
    """Top rails and regularly spaced posts following a plan path."""

    kind: Literal["railing"]
    name: str = "Railing"
    level: str = "L1"
    points: list[PlanPointSpec] = Field(min_length=2)
    closed: bool = False
    base_offset: float = 0.0
    height: float = Field(default=1.0, gt=0)
    rail_size: float = Field(default=0.05, gt=0)
    post_size: float = Field(default=0.04, gt=0)
    post_spacing: float = Field(default=1.0, gt=0)


class SpaceComponentSpec(_ComponentSpec):
    """A named room or zone volume aggregated beneath its building storey."""

    kind: Literal["space"]
    name: str
    boundary: str
    level: str = "L1"
    height: float | None = Field(default=None, gt=0)
    base_offset: float = 0.0
    predefined_type: Literal[
        "SPACE",
        "PARKING",
        "GFA",
        "INTERNAL",
        "EXTERNAL",
        "USERDEFINED",
        "NOTDEFINED",
    ] = "INTERNAL"
    boundary_mode: Literal["inside_walls", "boundary"] = "inside_walls"

    @field_validator("predefined_type", mode="before")
    @classmethod
    def normalize_room_usage(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        normalized = value.strip().upper().replace("-", "_").replace(" ", "_")
        internal_room_uses = {
            "LIVING",
            "LIVING_ROOM",
            "KITCHEN",
            "DINING",
            "DINING_ROOM",
            "BEDROOM",
            "BATHROOM",
            "TOILET",
            "WC",
            "HALL",
            "HALLWAY",
            "CORRIDOR",
            "LOBBY",
            "ENTRY",
            "FOYER",
            "OFFICE",
            "STORAGE",
            "UTILITY",
            "LAUNDRY",
            "LANDING",
        }
        if normalized in internal_room_uses:
            return "INTERNAL"
        return normalized


class PointElementComponentSpec(_ComponentSpec):
    """A placed object for furniture, sanitary fixtures, equipment, and proxies."""

    kind: Literal["point_element"]
    name: str
    level: str = "L1"
    position: PlanPointSpec
    length: float = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    base_offset: float = 0.0
    rotation_degrees: float = 0.0
    ifc_class: str = "IfcBuildingElementProxy"
    predefined_type: str | None = None


class FurnitureComponentSpec(_ComponentSpec):
    """A catalog furnishing shared by CAD and from-zero generation workflows."""

    kind: Literal["furniture"]
    name: str
    level: str = "L1"
    position: PlanPointSpec
    length: float = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    base_offset: float = 0.0
    rotation_degrees: float = 0.0
    furniture_type: FurnitureType = "other"
    ifc_class: str = "IfcFurnishingElement"
    predefined_type: str | None = None

    @model_validator(mode="before")
    @classmethod
    def apply_catalog_defaults(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        result = dict(value)
        definition = get_furniture_definition(str(result.get("furniture_type", "other")))
        length, width, height = definition.default_size
        result.setdefault("length", length)
        result.setdefault("width", width)
        result.setdefault("height", height)
        result.setdefault("ifc_class", definition.ifc_class)
        if definition.predefined_type:
            result.setdefault("predefined_type", definition.predefined_type)
        result.setdefault(
            "appearance",
            {
                "name": definition.label,
                "color": definition.color,
                "material": definition.material,
            },
        )
        return result


SemanticComponentSpec = Annotated[
    ShellComponentSpec
    | ColumnSetComponentSpec
    | WallPathComponentSpec
    | SlabComponentSpec
    | BeamPathComponentSpec
    | LinearRouteComponentSpec
    | AreaComponentSpec
    | RoofComponentSpec
    | CurtainWallComponentSpec
    | DoorComponentSpec
    | WindowComponentSpec
    | OpeningComponentSpec
    | StairComponentSpec
    | RampComponentSpec
    | RailingComponentSpec
    | SpaceComponentSpec
    | FurnitureComponentSpec
    | PointElementComponentSpec,
    Field(discriminator="kind"),
]


class BuildingLayoutSpec(_SpecModel):
    """Declarative BIM layout resolved by deterministic geometry code."""

    levels: list[LevelSpec] = Field(default_factory=list)
    grid: GridSystemSpec | None = None
    boundaries: list[BoundarySpec] = Field(default_factory=list)
    components: list[SemanticComponentSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_names(self) -> BuildingLayoutSpec:
        level_names = [level.name.strip() for level in self.levels]
        boundary_names = [boundary.name.strip() for boundary in self.boundaries]
        if any(not name for name in (*level_names, *boundary_names)):
            raise ValueError("level and boundary names cannot be empty")
        if len(level_names) != len(set(level_names)):
            raise ValueError("level names must be unique")
        if len(boundary_names) != len(set(boundary_names)):
            raise ValueError("boundary names must be unique")
        return self


@dataclass(frozen=True)
class CompiledBuildingLayout:
    levels: list[dict[str, Any]]
    elements: list[dict[str, Any]]
    boundaries: dict[str, list[tuple[float, float]]]
    relationship_checks: list[dict[str, Any]]
    relationships: list[dict[str, Any]]


def _polygon_area(points: list[tuple[float, float]]) -> float:
    return sum(
        x1 * y2 - x2 * y1
        for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1])
    ) / 2.0


def _cross(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_intersect(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
    tolerance: float = 1e-9,
) -> bool:
    ab_c = _cross(a, b, c)
    ab_d = _cross(a, b, d)
    cd_a = _cross(c, d, a)
    cd_b = _cross(c, d, b)
    return ab_c * ab_d < -tolerance and cd_a * cd_b < -tolerance


def validate_polygon(points: list[tuple[float, float]], name: str = "polygon") -> None:
    if len(points) < 3:
        raise ValueError(f"{name} must contain at least three points")
    if len(set(points)) != len(points):
        raise ValueError(f"{name} cannot contain duplicate points")
    if abs(_polygon_area(points)) <= 1e-9:
        raise ValueError(f"{name} must enclose a non-zero area")
    count = len(points)
    for first in range(count):
        a, b = points[first], points[(first + 1) % count]
        for second in range(first + 1, count):
            if second in {first, (first + 1) % count}:
                continue
            if first == 0 and second == count - 1:
                continue
            c, d = points[second], points[(second + 1) % count]
            if _segments_intersect(a, b, c, d):
                raise ValueError(f"{name} cannot self-intersect")


def _point_on_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
    tolerance: float = 1e-7,
) -> bool:
    if abs(_cross(start, end, point)) > tolerance:
        return False
    return (
        min(start[0], end[0]) - tolerance <= point[0] <= max(start[0], end[0]) + tolerance
        and min(start[1], end[1]) - tolerance <= point[1] <= max(start[1], end[1]) + tolerance
    )


def point_in_polygon(
    point: tuple[float, float],
    polygon: list[tuple[float, float]],
) -> bool:
    for start, end in zip(polygon, polygon[1:] + polygon[:1]):
        if _point_on_segment(point, start, end):
            return True
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1]):
        if (y1 > y) != (y2 > y):
            crossing_x = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < crossing_x:
                inside = not inside
    return inside


def _line_intersection(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> tuple[float, float] | None:
    denominator = (a[0] - b[0]) * (c[1] - d[1]) - (a[1] - b[1]) * (c[0] - d[0])
    if abs(denominator) <= 1e-12:
        return None
    determinant_ab = a[0] * b[1] - a[1] * b[0]
    determinant_cd = c[0] * d[1] - c[1] * d[0]
    return (
        (determinant_ab * (c[0] - d[0]) - (a[0] - b[0]) * determinant_cd)
        / denominator,
        (determinant_ab * (c[1] - d[1]) - (a[1] - b[1]) * determinant_cd)
        / denominator,
    )


def _offset_polygon_edges(
    points: list[tuple[float, float]],
    distances: list[float],
) -> list[tuple[float, float]]:
    if len(points) != len(distances):
        raise ValueError("polygon edge offsets must match its edge count")
    orientation = 1.0 if _polygon_area(points) > 0 else -1.0
    offset_edges = []
    for (start, end), distance in zip(
        zip(points, points[1:] + points[:1]), distances
    ):
        dx, dy = end[0] - start[0], end[1] - start[1]
        length = math.hypot(dx, dy)
        if length <= 1e-12:
            raise ValueError("boundary edges must have non-zero length")
        normal = (-dy / length * orientation, dx / length * orientation)
        offset_edges.append(
            (
                (start[0] + normal[0] * distance, start[1] + normal[1] * distance),
                (end[0] + normal[0] * distance, end[1] + normal[1] * distance),
            )
        )
    inset = []
    for index, edge in enumerate(offset_edges):
        previous = offset_edges[index - 1]
        intersection = _line_intersection(previous[0], previous[1], edge[0], edge[1])
        inset.append(intersection or edge[0])
    validate_polygon(inset, "offset polygon")
    return inset


def _inset_polygon(
    points: list[tuple[float, float]],
    distance: float,
) -> list[tuple[float, float]]:
    return _offset_polygon_edges(points, [distance] * len(points))


def _boundary_segment_inward_normal(
    start: tuple[float, float],
    end: tuple[float, float],
    boundary: list[tuple[float, float]],
) -> tuple[float, float] | None:
    """Return the inward unit normal when a segment lies on a boundary edge."""
    orientation = 1.0 if _polygon_area(boundary) > 0 else -1.0
    for edge_start, edge_end in zip(boundary, boundary[1:] + boundary[:1]):
        if not (
            _point_on_segment(start, edge_start, edge_end)
            and _point_on_segment(end, edge_start, edge_end)
        ):
            continue
        dx = edge_end[0] - edge_start[0]
        dy = edge_end[1] - edge_start[1]
        length = math.hypot(dx, dy)
        if length <= 1e-12:
            continue
        return (-dy / length * orientation, dx / length * orientation)
    return None


def _space_boundary_inside_walls(
    boundary: list[tuple[float, float]],
    elements: list[dict[str, Any]],
    storey: int,
) -> list[tuple[float, float]]:
    """Offset each room edge to the inner face of an adjacent wall segment."""
    orientation = 1.0 if _polygon_area(boundary) > 0 else -1.0
    walls = [
        element
        for element in elements
        if element["storey"] == storey
        and element["shape"] == "segment"
        and element["ifc_class"]
        in {"IfcWall", "IfcWallStandardCase", "IfcCurtainWall"}
    ]
    edge_offsets: list[float] = []
    tolerance = 1e-7
    for edge_start, edge_end in zip(boundary, boundary[1:] + boundary[:1]):
        edge_dx = edge_end[0] - edge_start[0]
        edge_dy = edge_end[1] - edge_start[1]
        edge_length = math.hypot(edge_dx, edge_dy)
        tangent = (edge_dx / edge_length, edge_dy / edge_length)
        inward = (-tangent[1] * orientation, tangent[0] * orientation)
        candidates: list[float] = []
        for wall in walls:
            wall_start, wall_end = wall["start"], wall["end"]
            wall_dx = wall_end[0] - wall_start[0]
            wall_dy = wall_end[1] - wall_start[1]
            wall_length = math.hypot(wall_dx, wall_dy)
            if wall_length <= tolerance:
                continue
            parallel_error = abs(edge_dx * wall_dy - edge_dy * wall_dx)
            if parallel_error > edge_length * wall_length * tolerance:
                continue
            start_distance = (
                (wall_start[0] - edge_start[0]) * inward[0]
                + (wall_start[1] - edge_start[1]) * inward[1]
            )
            end_distance = (
                (wall_end[0] - edge_start[0]) * inward[0]
                + (wall_end[1] - edge_start[1]) * inward[1]
            )
            half_width = wall["cross_section_width"] / 2
            centre_distance = (start_distance + end_distance) / 2
            if (
                abs(start_distance - end_distance) > tolerance
                or centre_distance < -half_width - tolerance
                or centre_distance > half_width + tolerance
            ):
                continue
            projections = [
                (point[0] - edge_start[0]) * tangent[0]
                + (point[1] - edge_start[1]) * tangent[1]
                for point in (wall_start, wall_end)
            ]
            overlap = min(edge_length, max(projections)) - max(0.0, min(projections))
            if overlap <= tolerance:
                continue
            candidates.append(max(0.0, centre_distance + half_width))
        edge_offsets.append(max(candidates, default=0.0))
    if not any(offset > tolerance for offset in edge_offsets):
        return boundary
    return _offset_polygon_edges(boundary, edge_offsets)


def _resolve_point(
    point: PlanPointSpec,
    grid: GridSystemSpec | None,
) -> tuple[float, float]:
    if isinstance(point, XYPointSpec):
        return (point.x, point.y)
    if grid is None:
        raise ValueError("grid points require a grid system")
    x_axes = {axis.name: axis.coordinate for axis in grid.x_axes}
    y_axes = {axis.name: axis.coordinate for axis in grid.y_axes}
    if point.x_axis not in x_axes or point.y_axis not in y_axes:
        raise ValueError(
            f"unknown grid intersection {point.x_axis}-{point.y_axis}"
        )
    return (
        x_axes[point.x_axis] + point.offset_x,
        y_axes[point.y_axis] + point.offset_y,
    )


def _rectangle_points(
    boundary: RectangleBoundarySpec,
    default_length: float,
    default_width: float,
) -> list[tuple[float, float]]:
    length = boundary.length or default_length
    width = boundary.width or default_width
    angle = math.radians(boundary.rotation_degrees)
    cosine, sine = math.cos(angle), math.sin(angle)
    origin_x, origin_y = boundary.origin
    points = []
    for local_x, local_y in ((0.0, 0.0), (length, 0.0), (length, width), (0.0, width)):
        points.append(
            (
                origin_x + local_x * cosine - local_y * sine,
                origin_y + local_x * sine + local_y * cosine,
            )
        )
    return points


def _level_map(
    layout: BuildingLayoutSpec,
    default_storeys: int,
    default_storey_height: float,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if layout.levels:
        ordered = sorted(layout.levels, key=lambda level: level.elevation)
        levels = [level.model_dump() for level in ordered]
    else:
        levels = [
            {
                "name": f"L{index + 1}",
                "elevation": index * default_storey_height,
                "height": default_storey_height,
            }
            for index in range(default_storeys)
        ]
    by_name = {level["name"]: {**level, "index": index} for index, level in enumerate(levels)}
    if len(by_name) != len(levels):
        raise ValueError("level names must be unique")
    return levels, by_name


def _element_box(
    ifc_class: str,
    name: str,
    storey: int,
    centre: tuple[float, float, float],
    length: float,
    width: float,
    height: float,
    rotation_degrees: float = 0.0,
) -> dict[str, Any]:
    return {
        "ifc_class": ifc_class,
        "name": name,
        "storey": storey,
        "shape": "box",
        "position": list(centre),
        "length": length,
        "width": width,
        "height": height,
        "rotation_degrees": rotation_degrees,
    }


def _element_segment(
    ifc_class: str,
    name: str,
    storey: int,
    start: tuple[float, float, float],
    end: tuple[float, float, float],
    width: float,
    height: float,
) -> dict[str, Any]:
    return {
        "ifc_class": ifc_class,
        "name": name,
        "storey": storey,
        "shape": "segment",
        "start": list(start),
        "end": list(end),
        "cross_section_width": width,
        "cross_section_height": height,
    }


def _element_prism(
    ifc_class: str,
    name: str,
    storey: int,
    footprint: list[tuple[float, float]],
    base_z: float,
    height: float,
) -> dict[str, Any]:
    return {
        "ifc_class": ifc_class,
        "name": name,
        "storey": storey,
        "shape": "prism",
        "footprint": [list(point) for point in footprint],
        "base_z": base_z,
        "height": height,
    }


def _element_mesh(
    ifc_class: str,
    name: str,
    storey: int,
    vertices: list[tuple[float, float, float]],
    faces: list[list[int]],
) -> dict[str, Any]:
    origin = vertices[0]
    return {
        "ifc_class": ifc_class,
        "name": name,
        "storey": storey,
        "shape": "mesh",
        "position": list(origin),
        "vertices": [
            [x - origin[0], y - origin[1], z - origin[2]]
            for x, y, z in vertices
        ],
        "faces": faces,
    }


def _sloped_panel_mesh(
    top: list[tuple[float, float, float]],
    vertical_thickness: float,
) -> tuple[list[tuple[float, float, float]], list[list[int]]]:
    if len(top) < 3:
        raise ValueError("a roof panel requires at least three vertices")
    vertices = top + [
        (x, y, z - vertical_thickness) for x, y, z in top
    ]
    count = len(top)
    faces = [list(range(count)), list(reversed(range(count, count * 2)))]
    faces.extend(
        [index, index + count, (index + 1) % count + count, (index + 1) % count]
        for index in range(count)
    )
    return vertices, faces


def _triangular_wall_mesh(
    eave_a: tuple[float, float],
    eave_b: tuple[float, float],
    ridge: tuple[float, float],
    eave_z: float,
    ridge_z: float,
    inward: tuple[float, float],
    thickness: float,
) -> tuple[list[tuple[float, float, float]], list[list[int]]]:
    front = [
        (eave_a[0], eave_a[1], eave_z),
        (eave_b[0], eave_b[1], eave_z),
        (ridge[0], ridge[1], ridge_z),
    ]
    back = [
        (x + inward[0] * thickness, y + inward[1] * thickness, z)
        for x, y, z in front
    ]
    return front + back, [
        [0, 1, 2],
        [5, 4, 3],
        [0, 3, 4, 1],
        [1, 4, 5, 2],
        [2, 5, 3, 0],
    ]


def _profile_wall_mesh(
    profile: list[tuple[float, float, float]],
    inward: tuple[float, float],
    thickness: float,
) -> tuple[list[tuple[float, float, float]], list[list[int]]]:
    """Extrude a vertical end-wall profile into a closed prismatic mesh."""
    clean: list[tuple[float, float, float]] = []
    for point in profile:
        if not clean or math.dist(clean[-1], point) > 1e-9:
            clean.append(point)
    if len(clean) >= 2 and math.dist(clean[0], clean[-1]) <= 1e-9:
        clean.pop()
    if len(clean) < 3:
        raise ValueError("a roof enclosure profile requires at least three vertices")
    back = [
        (x + inward[0] * thickness, y + inward[1] * thickness, z)
        for x, y, z in clean
    ]
    count = len(clean)
    faces = [list(range(count)), list(reversed(range(count, count * 2)))]
    faces.extend(
        [index, index + count, (index + 1) % count + count, (index + 1) % count]
        for index in range(count)
    )
    return clean + back, faces


def _roof_rectangle_axes(
    boundary: list[tuple[float, float]],
    ridge_direction: str,
) -> tuple[
    tuple[float, float],
    tuple[float, float],
    tuple[float, float],
    tuple[float, float],
]:
    if len(boundary) != 4:
        raise ValueError("shed, gable, and hip roofs require a rectangular boundary")
    p0, p1, p2, p3 = boundary
    edge_1 = (p1[0] - p0[0], p1[1] - p0[1])
    edge_2 = (p3[0] - p0[0], p3[1] - p0[1])
    length_1, length_2 = math.hypot(*edge_1), math.hypot(*edge_2)
    expected_p2 = (p1[0] + edge_2[0], p1[1] + edge_2[1])
    dot = edge_1[0] * edge_2[0] + edge_1[1] * edge_2[1]
    tolerance = max(length_1, length_2, 1.0) * 1e-6
    if (
        length_1 <= 1e-9
        or length_2 <= 1e-9
        or abs(dot) > length_1 * length_2 * 1e-6
        or math.dist(expected_p2, p2) > tolerance
    ):
        raise ValueError("shed, gable, and hip roofs require a true rectangle")
    unit_1 = (edge_1[0] / length_1, edge_1[1] / length_1)
    unit_2 = (edge_2[0] / length_2, edge_2[1] / length_2)
    if ridge_direction == "long":
        along_first = length_1 >= length_2
    elif ridge_direction == "short":
        along_first = length_1 < length_2
    elif ridge_direction == "x":
        along_first = abs(unit_1[0]) >= abs(unit_2[0])
    else:
        along_first = abs(unit_1[1]) >= abs(unit_2[1])
    if along_first:
        return p0, p1, p3, p2
    return p0, p3, p1, p2


def _decorate_element(
    element: dict[str, Any],
    component: _ComponentSpec,
    *,
    attributes: dict[str, Any] | None = None,
    contain: bool = True,
) -> dict[str, Any]:
    if component.appearance is not None:
        element["appearance"] = component.appearance.model_dump(exclude_none=True)
    if attributes:
        element["attributes"] = attributes
    element["contain"] = contain
    return element


def _assembly_element(
    ifc_class: str,
    name: str,
    storey: int,
    position: tuple[float, float, float],
    component: _ComponentSpec,
    attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _decorate_element(
        {
            "ifc_class": ifc_class,
            "name": name,
            "storey": storey,
            "shape": "none",
            "position": list(position),
        },
        component,
        attributes=attributes,
    )


def _path_segments(
    points: list[tuple[float, float]],
    closed: bool,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    segments = list(zip(points, points[1:]))
    if closed:
        segments.append((points[-1], points[0]))
    return segments


def _inside_column_centre(
    vertex: tuple[float, float],
    polygon: list[tuple[float, float]],
    section_width: float,
    section_depth: float,
) -> tuple[float, float]:
    centroid = (
        sum(point[0] for point in polygon) / len(polygon),
        sum(point[1] for point in polygon) / len(polygon),
    )
    sign_x = 1.0 if centroid[0] >= vertex[0] else -1.0
    sign_y = 1.0 if centroid[1] >= vertex[1] else -1.0
    candidate = (
        vertex[0] + sign_x * section_width / 2,
        vertex[1] + sign_y * section_depth / 2,
    )

    def corners_inside(centre: tuple[float, float]) -> bool:
        return all(
            point_in_polygon(
                (centre[0] + dx * section_width / 2, centre[1] + dy * section_depth / 2),
                polygon,
            )
            for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        )

    if corners_inside(candidate):
        return candidate
    direction_x, direction_y = centroid[0] - vertex[0], centroid[1] - vertex[1]
    direction_length = math.hypot(direction_x, direction_y)
    if direction_length <= 1e-12:
        raise ValueError("cannot derive an inward direction for a boundary column")
    unit_x, unit_y = direction_x / direction_length, direction_y / direction_length
    step = max(section_width, section_depth) / 4
    for index in range(1, 41):
        candidate = (vertex[0] + unit_x * step * index, vertex[1] + unit_y * step * index)
        if corners_inside(candidate):
            return candidate
    raise ValueError("a boundary column section does not fit inside its boundary")


def compile_building_layout(
    layout_value: BuildingLayoutSpec | dict[str, Any],
    *,
    default_length: float,
    default_width: float,
    default_storeys: int,
    default_storey_height: float,
    default_thickness: float,
) -> CompiledBuildingLayout:
    layout = (
        layout_value
        if isinstance(layout_value, BuildingLayoutSpec)
        else BuildingLayoutSpec.model_validate(layout_value)
    )
    levels, levels_by_name = _level_map(layout, default_storeys, default_storey_height)
    boundaries: dict[str, list[tuple[float, float]]] = {
        "main": [(0.0, 0.0), (default_length, 0.0), (default_length, default_width), (0.0, default_width)]
    }
    for boundary in layout.boundaries:
        if isinstance(boundary, RectangleBoundarySpec):
            points = _rectangle_points(boundary, default_length, default_width)
        else:
            points = [_resolve_point(point, layout.grid) for point in boundary.points]
        validate_polygon(points, f"boundary {boundary.name}")
        boundaries[boundary.name] = points

    elements: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    relationships: list[dict[str, Any]] = []
    hosted_components: list[
        DoorComponentSpec | WindowComponentSpec | OpeningComponentSpec
    ] = []
    space_components: list[SpaceComponentSpec] = []

    def get_level(name: str) -> dict[str, Any]:
        if name not in levels_by_name:
            raise ValueError(f"unknown level {name}")
        return levels_by_name[name]

    def get_boundary(name: str) -> list[tuple[float, float]]:
        if name not in boundaries:
            raise ValueError(f"unknown boundary {name}")
        return boundaries[name]

    for component in layout.components:
        level = get_level(component.level)
        storey = int(level["index"])
        if isinstance(
            component, (DoorComponentSpec, WindowComponentSpec, OpeningComponentSpec)
        ):
            hosted_components.append(component)
            continue
        if isinstance(component, SpaceComponentSpec):
            space_components.append(component)
            continue
        if isinstance(component, ShellComponentSpec):
            boundary = get_boundary(component.boundary)
            wall_thickness = component.wall_thickness or default_thickness
            slab_thickness = component.slab_thickness or min(default_thickness, level["height"] / 4)
            base_z = level["elevation"] + component.base_offset
            if component.include_slab:
                elements.append(
                    _decorate_element(
                        _element_prism(
                        "IfcSlab",
                        f"{component.name} Slab",
                        storey,
                        boundary,
                        base_z,
                        slab_thickness,
                        ),
                        component,
                    )
                )
            if component.include_walls:
                wall_base = base_z
                wall_height = component.wall_height or (
                    level["elevation"] + level["height"] - wall_base
                )
                if wall_height <= 0:
                    raise ValueError(f"{component.name} wall height must be greater than zero")
                level_top = level["elevation"] + level["height"]
                if wall_base + wall_height > level_top + 1e-9:
                    raise ValueError(
                        f"{component.name} walls exceed the top of level {component.level}"
                    )
                wall_path = _inset_polygon(boundary, wall_thickness / 2)
                for index, (start, end) in enumerate(_path_segments(wall_path, True), start=1):
                    centre_z = wall_base + wall_height / 2
                    wall = _decorate_element(
                        _element_segment(
                            "IfcWall",
                            f"{component.name} Wall {index}",
                            storey,
                            (start[0], start[1], centre_z),
                            (end[0], end[1], centre_z),
                            wall_thickness,
                            wall_height,
                        ),
                        component,
                    )
                    original_start = boundary[index - 1]
                    original_end = boundary[index % len(boundary)]
                    inward = _boundary_segment_inward_normal(
                        original_start, original_end, boundary
                    )
                    if inward is not None:
                        wall["host_inward_normal"] = list(inward)
                    elements.append(wall)
        elif isinstance(component, ColumnSetComponentSpec):
            boundary = get_boundary(component.boundary)
            if component.placement == "boundary_vertices":
                locations = [
                    (
                        _inside_column_centre(
                            vertex,
                            boundary,
                            component.section_width,
                            component.section_depth,
                        )
                        if component.alignment == "inside"
                        else vertex
                    )
                    for vertex in boundary
                ]
            elif component.placement == "grid_intersections":
                locations = [
                    _resolve_point(
                        GridPointSpec(
                            kind="grid",
                            x_axis=intersection.x_axis,
                            y_axis=intersection.y_axis,
                            offset_x=intersection.offset_x,
                            offset_y=intersection.offset_y,
                        ),
                        layout.grid,
                    )
                    for intersection in component.grid_intersections
                ]
            else:
                locations = [_resolve_point(point, layout.grid) for point in component.points]
            base_z = level["elevation"] + component.base_offset
            if component.top_level is not None:
                top_level = get_level(component.top_level)
                height = top_level["elevation"] - base_z
            else:
                height = component.height or level["height"]
            if height <= 0:
                raise ValueError(f"{component.name} column height must be greater than zero")
            names = []
            for index, (x, y) in enumerate(locations, start=1):
                name = f"{component.name} {index}"
                names.append(name)
                elements.append(
                    _decorate_element(
                        _element_box(
                        component.ifc_class,
                        name,
                        storey,
                        (x, y, base_z + height / 2),
                        component.section_width,
                        component.section_depth,
                        height,
                        ),
                        component,
                    )
                )
            if component.placement == "boundary_vertices" and component.alignment == "inside":
                checks.append(
                    {
                        "type": "inside_boundary",
                        "element_names": names,
                        "boundary": boundary,
                    }
                )
            if component.placement == "grid_intersections":
                checks.append(
                    {
                        "type": "centres_at_points",
                        "element_names": names,
                        "points": locations,
                    }
                )
        elif isinstance(component, WallPathComponentSpec):
            points = [_resolve_point(point, layout.grid) for point in component.points]
            height = component.height or level["height"]
            centre_z = level["elevation"] + component.base_offset + height / 2
            alignment_boundary = get_boundary(component.boundary)
            for index, (start, end) in enumerate(_path_segments(points, component.closed), start=1):
                inward = None
                if component.alignment != "centered":
                    inward = _boundary_segment_inward_normal(
                        start, end, alignment_boundary
                    )
                    if component.alignment == "inside" and inward is None:
                        raise ValueError(
                            f"{component.name} segment {index} does not lie on "
                            f"boundary {component.boundary}"
                        )
                aligned_start, aligned_end = start, end
                if inward is not None:
                    offset_x = inward[0] * component.thickness / 2
                    offset_y = inward[1] * component.thickness / 2
                    aligned_start = (start[0] + offset_x, start[1] + offset_y)
                    aligned_end = (end[0] + offset_x, end[1] + offset_y)
                wall = _decorate_element(
                    _element_segment(
                        component.ifc_class,
                        f"{component.name} {index}",
                        storey,
                        (aligned_start[0], aligned_start[1], centre_z),
                        (aligned_end[0], aligned_end[1], centre_z),
                        component.thickness,
                        height,
                    ),
                    component,
                )
                if inward is not None:
                    wall["host_inward_normal"] = list(inward)
                elements.append(wall)
        elif isinstance(component, SlabComponentSpec):
            boundary = get_boundary(component.boundary)
            elements.append(
                _decorate_element(
                    _element_prism(
                    component.ifc_class,
                    component.name,
                    storey,
                    boundary,
                    level["elevation"] + component.base_offset,
                    component.thickness,
                    ),
                    component,
                )
            )
        elif isinstance(component, BeamPathComponentSpec):
            points = [_resolve_point(point, layout.grid) for point in component.points]
            centre_z = level["elevation"] + (
                component.centreline_height
                if component.centreline_height is not None
                else level["height"] - component.section_height / 2
            )
            for index, (start, end) in enumerate(_path_segments(points, component.closed), start=1):
                elements.append(
                    _decorate_element(
                        _element_segment(
                        component.ifc_class,
                        f"{component.name} {index}",
                        storey,
                        (start[0], start[1], centre_z),
                        (end[0], end[1], centre_z),
                        component.section_width,
                        component.section_height,
                        ),
                        component,
                    )
                )
        elif isinstance(component, LinearRouteComponentSpec):
            points = [_resolve_point(point, layout.grid) for point in component.points]
            centre_z = level["elevation"] + (
                component.elevation
                if component.elevation is not None
                else level["height"] * 0.8
            )
            for index, (start, end) in enumerate(_path_segments(points, False), start=1):
                elements.append(
                    _decorate_element(
                        _element_segment(
                        component.ifc_class,
                        f"{component.name} {index}",
                        storey,
                        (start[0], start[1], centre_z),
                        (end[0], end[1], centre_z),
                        component.cross_section_width,
                        component.cross_section_height,
                        ),
                        component,
                    )
                )
        elif isinstance(component, AreaComponentSpec):
            boundary = get_boundary(component.boundary)
            attributes = (
                {"PredefinedType": component.predefined_type}
                if component.predefined_type
                else None
            )
            elements.append(
                _decorate_element(
                    _element_prism(
                        component.ifc_class,
                        component.name,
                        storey,
                        boundary,
                        level["elevation"] + component.base_offset,
                        component.thickness,
                    ),
                    component,
                    attributes=attributes,
                )
            )
        elif isinstance(component, RoofComponentSpec):
            boundary = get_boundary(component.boundary)
            eave_z = level["elevation"] + component.base_offset
            if component.roof_type == "flat":
                elements.append(
                    _decorate_element(
                        _element_prism(
                            "IfcRoof",
                            component.name,
                            storey,
                            boundary,
                            eave_z,
                            component.thickness,
                        ),
                        component,
                        attributes={"PredefinedType": component.predefined_type},
                    )
                )
                continue

            a0, a1, b0, b1 = _roof_rectangle_axes(
                boundary, component.ridge_direction
            )
            roof_type_enum = {
                "shed": "SHED_ROOF",
                "gable": "GABLE_ROOF",
                "hip": "HIP_ROOF",
            }[component.roof_type]
            elements.append(
                _assembly_element(
                    "IfcRoof",
                    component.name,
                    storey,
                    (a0[0], a0[1], eave_z),
                    component,
                    {"PredefinedType": roof_type_enum},
                )
            )
            panel_tops: list[list[tuple[float, float, float]]] = []
            peak_z: float
            if component.roof_type == "shed":
                slope_vectors = {
                    "x+": (1.0, 0.0),
                    "x-": (-1.0, 0.0),
                    "y+": (0.0, 1.0),
                    "y-": (0.0, -1.0),
                }
                slope = slope_vectors[component.slope_direction]
                projections = [x * slope[0] + y * slope[1] for x, y in boundary]
                minimum, maximum = min(projections), max(projections)
                span = maximum - minimum
                if span <= 1e-9:
                    raise ValueError(
                        f"{component.name} has no span along {component.slope_direction}"
                    )
                rise = component.rise or span * math.tan(
                    math.radians(component.slope_degrees)
                )
                peak_z = eave_z + rise
                panel_tops.append(
                    [
                        (
                            x,
                            y,
                            eave_z + rise * ((projection - minimum) / span),
                        )
                        for (x, y), projection in zip(boundary, projections)
                    ]
                )
            else:
                span = math.dist(a0, b0)
                rise = component.rise or span / 2 * math.tan(
                    math.radians(component.slope_degrees)
                )
                peak_z = eave_z + rise
                ridge_start = (
                    (a0[0] + b0[0]) / 2,
                    (a0[1] + b0[1]) / 2,
                )
                ridge_end = (
                    (a1[0] + b1[0]) / 2,
                    (a1[1] + b1[1]) / 2,
                )
                if component.roof_type == "gable":
                    panel_tops.extend(
                        [
                            [
                                (a0[0], a0[1], eave_z),
                                (a1[0], a1[1], eave_z),
                                (ridge_end[0], ridge_end[1], peak_z),
                                (ridge_start[0], ridge_start[1], peak_z),
                            ],
                            [
                                (b1[0], b1[1], eave_z),
                                (b0[0], b0[1], eave_z),
                                (ridge_start[0], ridge_start[1], peak_z),
                                (ridge_end[0], ridge_end[1], peak_z),
                            ],
                        ]
                    )
                else:
                    ridge_length = math.dist(ridge_start, ridge_end)
                    unit = (
                        (ridge_end[0] - ridge_start[0]) / ridge_length,
                        (ridge_end[1] - ridge_start[1]) / ridge_length,
                    )
                    inset = min(span / 2, ridge_length / 2)
                    hip_start = (
                        ridge_start[0] + unit[0] * inset,
                        ridge_start[1] + unit[1] * inset,
                    )
                    hip_end = (
                        ridge_end[0] - unit[0] * inset,
                        ridge_end[1] - unit[1] * inset,
                    )
                    if math.dist(hip_start, hip_end) <= 1e-9:
                        apex = (
                            (hip_start[0] + hip_end[0]) / 2,
                            (hip_start[1] + hip_end[1]) / 2,
                            peak_z,
                        )
                        panel_tops.extend(
                            [
                                [(a0[0], a0[1], eave_z), (a1[0], a1[1], eave_z), apex],
                                [(b1[0], b1[1], eave_z), (b0[0], b0[1], eave_z), apex],
                                [(b0[0], b0[1], eave_z), (a0[0], a0[1], eave_z), apex],
                                [(a1[0], a1[1], eave_z), (b1[0], b1[1], eave_z), apex],
                            ]
                        )
                    else:
                        hs = (hip_start[0], hip_start[1], peak_z)
                        he = (hip_end[0], hip_end[1], peak_z)
                        panel_tops.extend(
                            [
                                [(a0[0], a0[1], eave_z), (a1[0], a1[1], eave_z), he, hs],
                                [(b1[0], b1[1], eave_z), (b0[0], b0[1], eave_z), hs, he],
                                [(b0[0], b0[1], eave_z), (a0[0], a0[1], eave_z), hs],
                                [(a1[0], a1[1], eave_z), (b1[0], b1[1], eave_z), he],
                            ]
                        )

            panel_names: list[str] = []
            for index, top in enumerate(panel_tops, start=1):
                vertices, faces = _sloped_panel_mesh(top, component.thickness)
                panel_name = f"{component.name} Panel {index}"
                panel_names.append(panel_name)
                panel = _decorate_element(
                    _element_mesh(
                        "IfcSlab", panel_name, storey, vertices, faces
                    ),
                    component,
                    attributes={"PredefinedType": "ROOF"},
                )
                if "appearance" not in panel:
                    panel["appearance"] = {
                        "name": "Roof",
                        "color": (0.55, 0.18, 0.12),
                        "material": "Roofing",
                    }
                elements.append(panel)
            relationships.append(
                {
                    "type": "aggregate",
                    "parent": component.name,
                    "children": panel_names,
                }
            )
            checks.append(
                {
                    "type": "roof_profile",
                    "element_names": panel_names,
                    "roof_type": component.roof_type,
                    "eave_z": eave_z,
                    "peak_z": peak_z,
                }
            )

            if component.roof_type == "gable" and component.include_gable_walls:
                ridge_length = math.dist(ridge_start, ridge_end)
                unit = (
                    (ridge_end[0] - ridge_start[0]) / ridge_length,
                    (ridge_end[1] - ridge_start[1]) / ridge_length,
                )
                if component.gable_wall_boundary:
                    closure_boundary = get_boundary(component.gable_wall_boundary)
                    ca0, ca1, cb0, cb1 = _roof_rectangle_axes(
                        closure_boundary,
                        component.ridge_direction,
                    )
                    cross_unit = (
                        (b0[0] - a0[0]) / span,
                        (b0[1] - a0[1]) / span,
                    )

                    def roof_z(point: tuple[float, float]) -> float:
                        projection = (
                            (point[0] - a0[0]) * cross_unit[0]
                            + (point[1] - a0[1]) * cross_unit[1]
                        )
                        ratio = min(max(projection / span, 0.0), 1.0)
                        return eave_z + rise * (1.0 - abs(2.0 * ratio - 1.0))

                    wall_profiles = [
                        (
                            ca0,
                            cb0,
                            ((ca0[0] + cb0[0]) / 2, (ca0[1] + cb0[1]) / 2),
                            unit,
                        ),
                        (
                            ca1,
                            cb1,
                            ((ca1[0] + cb1[0]) / 2, (ca1[1] + cb1[1]) / 2),
                            (-unit[0], -unit[1]),
                        ),
                    ]
                else:
                    wall_profiles = [
                        (a0, b0, ridge_start, unit),
                        (a1, b1, ridge_end, (-unit[0], -unit[1])),
                    ]
                for index, (end_a, end_b, ridge, inward) in enumerate(
                    wall_profiles,
                    start=1,
                ):
                    if component.gable_wall_boundary:
                        vertices, faces = _profile_wall_mesh(
                            [
                                (end_a[0], end_a[1], eave_z),
                                (end_b[0], end_b[1], eave_z),
                                (
                                    end_b[0],
                                    end_b[1],
                                    max(eave_z, roof_z(end_b) - component.thickness),
                                ),
                                (
                                    ridge[0],
                                    ridge[1],
                                    max(eave_z, peak_z - component.thickness),
                                ),
                                (
                                    end_a[0],
                                    end_a[1],
                                    max(eave_z, roof_z(end_a) - component.thickness),
                                ),
                            ],
                            inward,
                            component.gable_wall_thickness,
                        )
                    else:
                        vertices, faces = _triangular_wall_mesh(
                            end_a,
                            end_b,
                            ridge,
                            eave_z,
                            peak_z,
                            inward,
                            component.gable_wall_thickness,
                        )
                    elements.append(
                        _decorate_element(
                            _element_mesh(
                                "IfcWall",
                                f"{component.name} Gable Wall {index}",
                                storey,
                                vertices,
                                faces,
                            ),
                            component,
                        )
                    )
                if component.gable_wall_boundary:
                    cross_inward = (
                        (b0[0] - a0[0]) / span,
                        (b0[1] - a0[1]) / span,
                    )
                    for index, (start, end, inward) in enumerate(
                        [
                            (ca0, ca1, cross_inward),
                            (cb1, cb0, (-cross_inward[0], -cross_inward[1])),
                        ],
                        start=1,
                    ):
                        top_start = max(
                            eave_z, roof_z(start) - component.thickness
                        )
                        top_end = max(eave_z, roof_z(end) - component.thickness)
                        if max(top_start, top_end) <= eave_z + 1e-6:
                            continue
                        vertices, faces = _profile_wall_mesh(
                            [
                                (start[0], start[1], eave_z),
                                (end[0], end[1], eave_z),
                                (end[0], end[1], top_end),
                                (start[0], start[1], top_start),
                            ],
                            inward,
                            component.gable_wall_thickness,
                        )
                        elements.append(
                            _decorate_element(
                                _element_mesh(
                                    "IfcWall",
                                    f"{component.name} Eave Infill Wall {index}",
                                    storey,
                                    vertices,
                                    faces,
                                ),
                                component,
                            )
                        )
        elif isinstance(component, CurtainWallComponentSpec):
            points = [_resolve_point(point, layout.grid) for point in component.points]
            height = component.height or level["height"]
            centre_z = level["elevation"] + component.base_offset + height / 2
            for index, (start, end) in enumerate(
                _path_segments(points, component.closed), start=1
            ):
                elements.append(
                    _decorate_element(
                        _element_segment(
                            "IfcCurtainWall",
                            f"{component.name} {index}",
                            storey,
                            (start[0], start[1], centre_z),
                            (end[0], end[1], centre_z),
                            component.thickness,
                            height,
                        ),
                        component,
                    )
                )
        elif isinstance(component, StairComponentSpec):
            start = _resolve_point(component.start, layout.grid)
            end = _resolve_point(component.end, layout.grid)
            run_length = math.dist(start, end)
            if run_length <= 1e-9:
                raise ValueError(f"{component.name} stair start and end must differ")
            base_z = level["elevation"] + component.base_offset
            if component.top_level is not None:
                rise = get_level(component.top_level)["elevation"] - base_z
                if component.rise is not None and abs(component.rise - rise) > 1e-6:
                    raise ValueError(
                        f"{component.name} rise conflicts with top_level {component.top_level}"
                    )
            else:
                rise = float(component.rise)
            if rise <= 0:
                raise ValueError(f"{component.name} stair rise must be greater than zero")
            stair_name = component.name
            flight_name = f"{stair_name} Flight 1"
            elements.append(
                _assembly_element(
                    "IfcStair",
                    stair_name,
                    storey,
                    (start[0], start[1], base_z),
                    component,
                    {"PredefinedType": "STRAIGHT_RUN_STAIR"},
                )
            )
            flight = {
                "ifc_class": "IfcStairFlight",
                "name": flight_name,
                "storey": storey,
                "shape": "step_flight",
                "start": [start[0], start[1], base_z],
                "end": [end[0], end[1], base_z + rise],
                "width": component.width,
                "risers": component.risers,
            }
            elements.append(
                _decorate_element(
                    flight,
                    component,
                    attributes={
                        "NumberOfRisers": component.risers,
                        "NumberOfTreads": component.risers - 1,
                        "RiserHeight": rise / component.risers,
                        "TreadLength": run_length / component.risers,
                    },
                )
            )
            children = [flight_name]
            if component.landing_length > 0:
                tangent = (
                    (end[0] - start[0]) / run_length,
                    (end[1] - start[1]) / run_length,
                )
                angle = math.degrees(math.atan2(tangent[1], tangent[0]))
                landing_name = f"{stair_name} Landing"
                landing_centre = (
                    end[0] + tangent[0] * component.landing_length / 2,
                    end[1] + tangent[1] * component.landing_length / 2,
                    base_z + rise - component.landing_thickness / 2,
                )
                elements.append(
                    _decorate_element(
                        _element_box(
                            "IfcSlab",
                            landing_name,
                            storey,
                            landing_centre,
                            component.landing_length,
                            component.width,
                            component.landing_thickness,
                            angle,
                        ),
                        component,
                        attributes={"PredefinedType": "LANDING"},
                    )
                )
                children.append(landing_name)
            relationships.append(
                {"type": "aggregate", "parent": stair_name, "children": children}
            )
        elif isinstance(component, RampComponentSpec):
            start = _resolve_point(component.start, layout.grid)
            end = _resolve_point(component.end, layout.grid)
            run_length = math.dist(start, end)
            if run_length <= 1e-9:
                raise ValueError(f"{component.name} ramp start and end must differ")
            base_z = level["elevation"] + component.base_offset
            if component.top_level is not None:
                rise = get_level(component.top_level)["elevation"] - base_z
                if component.rise is not None and abs(component.rise - rise) > 1e-6:
                    raise ValueError(
                        f"{component.name} rise conflicts with top_level {component.top_level}"
                    )
            else:
                rise = float(component.rise)
            if rise <= 0:
                raise ValueError(f"{component.name} ramp rise must be greater than zero")
            ramp_name = component.name
            flight_name = f"{ramp_name} Flight 1"
            elements.append(
                _assembly_element(
                    "IfcRamp",
                    ramp_name,
                    storey,
                    (start[0], start[1], base_z),
                    component,
                    {"PredefinedType": "STRAIGHT_RUN_RAMP"},
                )
            )
            elements.append(
                _decorate_element(
                    _element_segment(
                        "IfcRampFlight",
                        flight_name,
                        storey,
                        (start[0], start[1], base_z + component.thickness / 2),
                        (
                            end[0],
                            end[1],
                            base_z + rise + component.thickness / 2,
                        ),
                        component.width,
                        component.thickness,
                    ),
                    component,
                )
            )
            relationships.append(
                {"type": "aggregate", "parent": ramp_name, "children": [flight_name]}
            )
        elif isinstance(component, RailingComponentSpec):
            points = [_resolve_point(point, layout.grid) for point in component.points]
            segments = _path_segments(points, component.closed)
            base_z = level["elevation"] + component.base_offset
            railing_name = component.name
            elements.append(
                _assembly_element(
                    "IfcRailing",
                    railing_name,
                    storey,
                    (points[0][0], points[0][1], base_z),
                    component,
                    {"PredefinedType": "HANDRAIL"},
                )
            )
            children: list[str] = []
            post_points: dict[tuple[float, float], tuple[float, float]] = {}
            for index, (start, end) in enumerate(segments, start=1):
                rail_name = f"{railing_name} Top Rail {index}"
                children.append(rail_name)
                elements.append(
                    _decorate_element(
                        _element_segment(
                            "IfcMember",
                            rail_name,
                            storey,
                            (start[0], start[1], base_z + component.height),
                            (end[0], end[1], base_z + component.height),
                            component.rail_size,
                            component.rail_size,
                        ),
                        component,
                    )
                )
                segment_length = math.dist(start, end)
                intervals = max(1, math.ceil(segment_length / component.post_spacing))
                for step in range(intervals + 1):
                    ratio = step / intervals
                    point = (
                        start[0] + (end[0] - start[0]) * ratio,
                        start[1] + (end[1] - start[1]) * ratio,
                    )
                    post_points[(round(point[0], 9), round(point[1], 9))] = point
            for index, point in enumerate(post_points.values(), start=1):
                post_name = f"{railing_name} Post {index}"
                children.append(post_name)
                elements.append(
                    _decorate_element(
                        _element_box(
                            "IfcMember",
                            post_name,
                            storey,
                            (point[0], point[1], base_z + component.height / 2),
                            component.post_size,
                            component.post_size,
                            component.height,
                        ),
                        component,
                    )
                )
            relationships.append(
                {"type": "aggregate", "parent": railing_name, "children": children}
            )
        elif isinstance(component, FurnitureComponentSpec):
            x, y = _resolve_point(component.position, layout.grid)
            attributes = (
                {"PredefinedType": component.predefined_type}
                if component.predefined_type
                else None
            )
            vertices, faces = build_furniture_mesh(
                component.furniture_type,
                component.length,
                component.width,
                component.height,
                centre=(x, y),
                base_z=level["elevation"] + component.base_offset,
                rotation_degrees=component.rotation_degrees,
            )
            elements.append(
                _decorate_element(
                    _element_mesh(
                        component.ifc_class,
                        component.name,
                        storey,
                        vertices,
                        faces,
                    ),
                    component,
                    attributes=attributes,
                )
            )
        elif isinstance(component, PointElementComponentSpec):
            x, y = _resolve_point(component.position, layout.grid)
            attributes = (
                {"PredefinedType": component.predefined_type}
                if component.predefined_type
                else None
            )
            elements.append(
                _decorate_element(
                    _element_box(
                        component.ifc_class,
                        component.name,
                        storey,
                        (
                            x,
                            y,
                            level["elevation"]
                            + component.base_offset
                            + component.height / 2,
                        ),
                        component.length,
                        component.width,
                        component.height,
                        component.rotation_degrees,
                    ),
                    component,
                    attributes=attributes,
                )
            )

    for component in space_components:
        level = get_level(component.level)
        storey = int(level["index"])
        height = component.height or level["height"] - component.base_offset
        if height <= 0:
            raise ValueError(f"{component.name} space height must be greater than zero")
        boundary = get_boundary(component.boundary)
        if component.boundary_mode == "inside_walls":
            boundary = _space_boundary_inside_walls(boundary, elements, storey)
        elements.append(
            _decorate_element(
                _element_prism(
                    "IfcSpace",
                    component.name,
                    storey,
                    boundary,
                    level["elevation"] + component.base_offset,
                    height,
                ),
                component,
                attributes={"PredefinedType": component.predefined_type},
                contain=False,
            )
        )

    element_by_name: dict[str, dict[str, Any]] = {}
    for element in elements:
        if element["name"] in element_by_name:
            raise ValueError(f"generated element names must be unique: {element['name']}")
        element_by_name[element["name"]] = element

    for component in hosted_components:
        level = get_level(component.level)
        storey = int(level["index"])
        host = element_by_name.get(component.host)
        if host is None:
            candidates = [
                element
                for name, element in element_by_name.items()
                if element["ifc_class"]
                in {"IfcWall", "IfcWallStandardCase", "IfcCurtainWall"}
                and (
                    name.startswith(f"{component.host} Wall ")
                    or name.startswith(f"{component.host} ")
                )
            ]
            candidates.sort(key=lambda item: item["name"])
            side_segments = {"south": 1, "east": 2, "north": 3, "west": 4}
            requested_segment = component.host_segment or (
                side_segments.get(component.host_side) if component.host_side else None
            )
            selected_segment = requested_segment or 1
            if not candidates:
                raise ValueError(
                    f"{component.name} references unknown host {component.host}; "
                    "use an exact generated wall name or a wall component name with "
                    "host_segment/host_side"
                )
            if selected_segment > len(candidates):
                raise ValueError(
                    f"{component.name} host {component.host} has no wall segment "
                    f"{selected_segment}; available segments: {len(candidates)}"
                )
            host = candidates[selected_segment - 1]
        resolved_host_name = host["name"]
        if host["ifc_class"] not in {"IfcWall", "IfcWallStandardCase", "IfcCurtainWall"}:
            raise ValueError(f"{component.name} host {resolved_host_name} is not a wall")
        if host["storey"] != storey:
            raise ValueError(f"{component.name} and host {resolved_host_name} must share a level")
        if host["shape"] != "segment":
            raise ValueError(
                f"{component.name} host {resolved_host_name} must be a wall path segment"
            )
        start = host["start"]
        end = host["end"]
        dx, dy = end[0] - start[0], end[1] - start[1]
        host_length = math.hypot(dx, dy)
        if host_length <= 1e-9:
            raise ValueError(f"{component.name} host {resolved_host_name} has zero length")
        if (
            component.distance_from_start - component.width / 2 < -1e-9
            or component.distance_from_start + component.width / 2 > host_length + 1e-9
        ):
            raise ValueError(f"{component.name} does not fit along host {resolved_host_name}")
        host_height = host["cross_section_height"]
        host_base = start[2] - host_height / 2
        if component.sill_height + component.height > host_height + 1e-9:
            raise ValueError(f"{component.name} exceeds host {resolved_host_name} height")
        tangent = (dx / host_length, dy / host_length)
        centre = (
            start[0] + tangent[0] * component.distance_from_start,
            start[1] + tangent[1] * component.distance_from_start,
            host_base + component.sill_height + component.height / 2,
        )
        opening_depth = host["cross_section_width"] + 2 * component.opening_clearance
        inward = host.get("host_inward_normal")
        if inward is not None:
            # Keep the exterior face flush with the footprint while retaining a
            # small inward overcut for reliable hosted-opening subtraction.
            opening_depth = host["cross_section_width"] + component.opening_clearance
            centre = (
                centre[0] + inward[0] * component.opening_clearance / 2,
                centre[1] + inward[1] * component.opening_clearance / 2,
                centre[2],
            )
        angle = math.degrees(math.atan2(tangent[1], tangent[0]))
        opening_name = f"{component.name} Opening"
        if opening_name in element_by_name or component.name in element_by_name:
            raise ValueError(f"generated element names must be unique: {component.name}")
        opening = _element_box(
            "IfcOpeningElement",
            opening_name,
            storey,
            centre,
            component.width,
            opening_depth,
            component.height,
            angle,
        )
        opening["contain"] = False
        elements.append(opening)
        element_by_name[opening_name] = opening
        relationships.append(
            {
                "type": "voids",
                "host": resolved_host_name,
                "opening": opening_name,
            }
        )
        if isinstance(component, OpeningComponentSpec):
            continue
        if isinstance(component, DoorComponentSpec):
            fill_class = "IfcDoor"
            fill_depth = component.panel_thickness
            attributes = {
                "OverallHeight": component.height,
                "OverallWidth": component.width,
                "PredefinedType": "DOOR",
                "OperationType": component.operation_type,
            }
        else:
            fill_class = "IfcWindow"
            fill_depth = component.frame_depth
            attributes = {
                "OverallHeight": component.height,
                "OverallWidth": component.width,
                "PredefinedType": "WINDOW",
                "PartitioningType": component.partitioning_type,
            }
        fill = _decorate_element(
            _element_box(
                fill_class,
                component.name,
                storey,
                centre,
                max(component.width - 0.04, component.width * 0.9),
                min(fill_depth, host["cross_section_width"]),
                max(component.height - 0.02, component.height * 0.95),
                angle,
            ),
            component,
            attributes=attributes,
        )
        elements.append(fill)
        element_by_name[component.name] = fill
        relationships.append(
            {
                "type": "fills",
                "opening": opening_name,
                "element": component.name,
            }
        )

    return CompiledBuildingLayout(
        levels=levels,
        elements=elements,
        boundaries=boundaries,
        relationship_checks=checks,
        relationships=relationships,
    )


def verify_relationship_checks(
    element_bounds: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    tolerance: float = 1e-6,
) -> list[str]:
    by_name = {item["name"]: item for item in element_bounds}
    errors: list[str] = []
    for check in checks:
        names = check["element_names"]
        missing = [name for name in names if name not in by_name]
        if missing:
            errors.append(f"relationship check is missing elements: {', '.join(missing)}")
            continue
        if check["type"] == "inside_boundary":
            polygon = check["boundary"]
            for name in names:
                bounds = by_name[name]
                minimum, maximum = bounds["min"], bounds["max"]
                corners = [
                    (minimum[0] + dx * (maximum[0] - minimum[0]), minimum[1] + dy * (maximum[1] - minimum[1]))
                    for dx, dy in ((0, 0), (1, 0), (1, 1), (0, 1))
                ]
                if not all(point_in_polygon(corner, polygon) for corner in corners):
                    errors.append(f"{name} is outside boundary {polygon}")
        elif check["type"] == "centres_at_points":
            for name, expected in zip(names, check["points"]):
                bounds = by_name[name]
                centre = (
                    (bounds["min"][0] + bounds["max"][0]) / 2,
                    (bounds["min"][1] + bounds["max"][1]) / 2,
                )
                if not all(abs(actual - target) <= tolerance for actual, target in zip(centre, expected)):
                    errors.append(f"{name} centre {centre} does not match grid point {expected}")
        elif check["type"] == "roof_profile":
            expected_count = {"shed": 1, "gable": 2, "hip": 4}[check["roof_type"]]
            if len(names) != expected_count:
                errors.append(
                    f"{check['roof_type']} roof requires {expected_count} panels; got {len(names)}"
                )
            for name in names:
                bounds = by_name[name]
                if abs(bounds["max"][2] - check["peak_z"]) > tolerance:
                    errors.append(
                        f"{name} peak {bounds['max'][2]} does not match {check['peak_z']}"
                    )
                if bounds["max"][2] - bounds["min"][2] <= tolerance:
                    errors.append(f"{name} is not sloped")
    return errors
