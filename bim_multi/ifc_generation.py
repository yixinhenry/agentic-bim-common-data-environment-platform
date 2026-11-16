from __future__ import annotations

import json
import math
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from . import projects, storage
from .building_spec import (
    COORDINATE_CONTRACT,
    BuildingLayoutSpec,
    compile_building_layout,
    validate_polygon,
    verify_relationship_checks,
)
from .domain import CDEState, Identity, MOD_ROLES, PROFILES

if TYPE_CHECKING:
    from .ifc_tools import ToolContext


MAX_ELEMENTS = 250
_SPECIALISTS = {Identity.ARC, Identity.STR, Identity.MEP}
_TARGET_FILES = {"ARC.ifc", "STR.ifc", "MEP.ifc"}
_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}
_CAD_ANALYSIS_MARKER = "CAD_ANALYSIS_JSON:\n"

_TEMPLATE_ALIASES = {
    "auto": "auto",
    "default": "auto",
    "empty": "empty",
    "spatial_only": "empty",
    "rectangular_building": "rectangular_shell",
    "rectangular_shell": "rectangular_shell",
    "structural_frame": "structural_frame",
    "linear_services": "linear_services",
    "service_run": "linear_services",
}
_TEMPLATES = {"empty", "rectangular_shell", "structural_frame", "linear_services"}


class BoxElementSpec(BaseModel):
    """One box-shaped IFC element positioned by its centre, in metres."""

    model_config = ConfigDict(extra="forbid")

    ifc_class: str
    name: str | None = None
    storey: int = Field(default=0, ge=0)
    shape: Literal["box"] = "box"
    position: tuple[float, float, float]
    length: float = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    rotation_degrees: float = 0.0


class SegmentElementSpec(BaseModel):
    """One linear IFC element between two endpoints, in metres."""

    model_config = ConfigDict(extra="forbid")

    ifc_class: str
    name: str | None = None
    storey: int = Field(default=0, ge=0)
    shape: Literal["segment"]
    start: tuple[float, float, float]
    end: tuple[float, float, float]
    cross_section_width: float = Field(gt=0)
    cross_section_height: float = Field(gt=0)


class PrismElementSpec(BaseModel):
    """One vertical extrusion from a closed building-local XY footprint."""

    model_config = ConfigDict(extra="forbid")

    ifc_class: str
    name: str | None = None
    storey: int = Field(default=0, ge=0)
    shape: Literal["prism"]
    footprint: list[tuple[float, float]] = Field(min_length=3)
    base_z: float
    height: float = Field(gt=0)


ElementSpec = BoxElementSpec | SegmentElementSpec | PrismElementSpec


def _path_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _LOCK_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.Lock())


def _finite_number(value: Any, name: str, *, positive: bool = False) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if positive and number <= 0:
        raise ValueError(f"{name} must be greater than zero")
    if abs(number) > 1_000_000:
        raise ValueError(f"{name} is outside the supported coordinate range")
    return number


def _vector(value: Any, name: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{name} must contain exactly three coordinates")
    return [_finite_number(item, f"{name}[{index}]") for index, item in enumerate(value)]


def _box_vertices(length: float, width: float, height: float) -> list[tuple[float, ...]]:
    return [
        (0.0, 0.0, 0.0),
        (length, 0.0, 0.0),
        (length, width, 0.0),
        (0.0, width, 0.0),
        (0.0, 0.0, height),
        (length, 0.0, height),
        (length, width, height),
        (0.0, width, height),
    ]


_BOX_FACES = [
    [0, 3, 2, 1],
    [4, 5, 6, 7],
    [0, 1, 5, 4],
    [1, 2, 6, 5],
    [2, 3, 7, 6],
    [3, 0, 4, 7],
]


def _box_element(
    ifc_class: str,
    name: str,
    storey: int,
    position: list[float],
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
        "position": [
            position[0] + length / 2,
            position[1] + width / 2,
            position[2] + height / 2,
        ],
        "length": length,
        "width": width,
        "height": height,
        "rotation_degrees": rotation_degrees,
    }


def _segment_element(
    ifc_class: str,
    name: str,
    storey: int,
    start: list[float],
    end: list[float],
    cross_section_width: float,
    cross_section_height: float,
) -> dict[str, Any]:
    return {
        "ifc_class": ifc_class,
        "name": name,
        "storey": storey,
        "shape": "segment",
        "start": start,
        "end": end,
        "cross_section_width": cross_section_width,
        "cross_section_height": cross_section_height,
    }


def _rectangular_shell(
    storeys: int,
    length: float,
    width: float,
    storey_height: float,
    thickness: float,
) -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    slab_thickness = min(thickness, storey_height / 4)
    for storey in range(storeys):
        elevation = storey * storey_height
        wall_base = elevation + slab_thickness
        wall_height = storey_height - slab_thickness
        label = f"L{storey + 1}"
        elements.extend(
            [
                _box_element(
                    "IfcSlab", f"{label} Slab", storey, [0, 0, elevation],
                    length, width, slab_thickness,
                ),
                _box_element(
                    "IfcWall", f"{label} South Wall", storey,
                    [0, 0, wall_base], length, thickness, wall_height,
                ),
                _box_element(
                    "IfcWall", f"{label} North Wall", storey,
                    [0, width - thickness, wall_base], length, thickness, wall_height,
                ),
                _box_element(
                    "IfcWall", f"{label} West Wall", storey,
                    [0, thickness, wall_base], thickness,
                    width - 2 * thickness, wall_height,
                ),
                _box_element(
                    "IfcWall", f"{label} East Wall", storey,
                    [length - thickness, thickness, wall_base], thickness,
                    width - 2 * thickness, wall_height,
                ),
            ]
        )
    return elements


def _structural_frame(
    storeys: int,
    length: float,
    width: float,
    storey_height: float,
    thickness: float,
) -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    column_size = max(0.25, thickness)
    beam_size = max(0.3, thickness)
    slab_thickness = min(max(0.15, thickness * 0.75), storey_height / 4)
    corners = [
        (0.0, 0.0),
        (length - column_size, 0.0),
        (0.0, width - column_size),
        (length - column_size, width - column_size),
    ]
    for storey in range(storeys):
        elevation = storey * storey_height
        top = elevation + storey_height - beam_size
        label = f"L{storey + 1}"
        for index, (x, y) in enumerate(corners, start=1):
            elements.append(
                _box_element(
                    "IfcColumn", f"{label} Column {index}", storey,
                    [x, y, elevation], column_size, column_size, storey_height,
                )
            )
        elements.extend(
            [
                _box_element(
                    "IfcBeam", f"{label} South Beam", storey,
                    [0, 0, top], length, beam_size, beam_size,
                ),
                _box_element(
                    "IfcBeam", f"{label} North Beam", storey,
                    [0, width - beam_size, top], length, beam_size, beam_size,
                ),
                _box_element(
                    "IfcBeam", f"{label} West Beam", storey,
                    [0, beam_size, top], beam_size, width - 2 * beam_size, beam_size,
                ),
                _box_element(
                    "IfcBeam", f"{label} East Beam", storey,
                    [length - beam_size, beam_size, top], beam_size,
                    width - 2 * beam_size, beam_size,
                ),
                _box_element(
                    "IfcSlab", f"{label} Structural Slab", storey,
                    [0, 0, elevation + storey_height], length, width, slab_thickness,
                ),
            ]
        )
    return elements


def _linear_services(
    storeys: int,
    length: float,
    width: float,
    storey_height: float,
    thickness: float,
) -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    service_size = max(0.1, min(thickness, 1.0))
    for storey in range(storeys):
        elevation = storey * storey_height
        service_z = elevation + min(storey_height * 0.8, storey_height - service_size)
        label = f"L{storey + 1}"
        elements.extend(
            [
                _segment_element(
                    "IfcDuctSegment", f"{label} Main Duct", storey,
                    [0.0, width * 0.4, service_z],
                    [length, width * 0.4, service_z],
                    service_size, service_size,
                ),
                _segment_element(
                    "IfcPipeSegment", f"{label} Main Pipe", storey,
                    [0.0, width * 0.6, service_z - service_size * 1.5],
                    [length, width * 0.6, service_z - service_size * 1.5],
                    service_size * 0.5, service_size * 0.5,
                ),
            ]
        )
    return elements


def _template_elements(
    template: str,
    storeys: int,
    length: float,
    width: float,
    storey_height: float,
    thickness: float,
) -> list[dict[str, Any]]:
    if template == "empty":
        return []
    if template == "rectangular_shell":
        return _rectangular_shell(storeys, length, width, storey_height, thickness)
    if template == "structural_frame":
        return _structural_frame(storeys, length, width, storey_height, thickness)
    if template == "linear_services":
        return _linear_services(storeys, length, width, storey_height, thickness)
    raise ValueError(f"Unsupported generation template: {template}")


def _normalise_elements(
    elements: list[ElementSpec | dict[str, Any]],
    storeys: int,
) -> list[dict[str, Any]]:
    if len(elements) > MAX_ELEMENTS:
        raise ValueError(f"A generated model may contain at most {MAX_ELEMENTS} elements")
    normalised = []
    for index, raw in enumerate(elements):
        if isinstance(raw, BaseModel):
            raw = raw.model_dump(exclude_none=True)
        if not isinstance(raw, dict):
            raise ValueError(f"elements[{index}] must be an object")
        ifc_class = str(raw.get("ifc_class", "")).strip()
        if not re.fullmatch(r"Ifc[A-Za-z0-9_]+", ifc_class):
            raise ValueError(f"elements[{index}].ifc_class must be a valid IFC class name")
        name = str(raw.get("name") or f"{ifc_class} {index + 1}").strip()[:255]
        try:
            storey = int(raw.get("storey", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"elements[{index}].storey must be an integer") from exc
        if storey < 0 or storey >= storeys:
            raise ValueError(f"elements[{index}].storey is outside the model storeys")
        shape = str(raw.get("shape", "box")).strip().lower()
        item: dict[str, Any] = {
            "ifc_class": ifc_class,
            "name": name,
            "storey": storey,
            "shape": shape,
        }
        if shape == "box":
            item.update(
                {
                    "position": _vector(raw.get("position", [0, 0, 0]), "position"),
                    "length": _finite_number(raw.get("length"), "length", positive=True),
                    "width": _finite_number(raw.get("width"), "width", positive=True),
                    "height": _finite_number(raw.get("height"), "height", positive=True),
                    "rotation_degrees": _finite_number(
                        raw.get("rotation_degrees", 0), "rotation_degrees"
                    ),
                }
            )
        elif shape == "segment":
            item.update(
                {
                    "start": _vector(raw.get("start"), "start"),
                    "end": _vector(raw.get("end"), "end"),
                    "cross_section_width": _finite_number(
                        raw.get("cross_section_width"),
                        "cross_section_width",
                        positive=True,
                    ),
                    "cross_section_height": _finite_number(
                        raw.get("cross_section_height"),
                        "cross_section_height",
                        positive=True,
                    ),
                }
            )
            if item["start"] == item["end"]:
                raise ValueError(f"elements[{index}] segment start and end must differ")
        elif shape == "prism":
            raw_footprint = raw.get("footprint")
            if not isinstance(raw_footprint, (list, tuple)):
                raise ValueError(f"elements[{index}].footprint must be a list of XY points")
            footprint = []
            for point_index, point in enumerate(raw_footprint):
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    raise ValueError(
                        f"elements[{index}].footprint[{point_index}] must contain X and Y"
                    )
                footprint.append(
                    (
                        _finite_number(point[0], f"footprint[{point_index}][0]"),
                        _finite_number(point[1], f"footprint[{point_index}][1]"),
                    )
                )
            validate_polygon(footprint, f"elements[{index}].footprint")
            item.update(
                {
                    "footprint": footprint,
                    "base_z": _finite_number(raw.get("base_z"), "base_z"),
                    "height": _finite_number(raw.get("height"), "height", positive=True),
                }
            )
        elif shape == "mesh":
            raw_vertices = raw.get("vertices")
            raw_faces = raw.get("faces")
            if not isinstance(raw_vertices, (list, tuple)) or len(raw_vertices) < 3:
                raise ValueError(f"elements[{index}].vertices must contain at least 3 points")
            vertices = [
                _vector(vertex, f"vertices[{vertex_index}]")
                for vertex_index, vertex in enumerate(raw_vertices)
            ]
            if not isinstance(raw_faces, (list, tuple)) or not raw_faces:
                raise ValueError(f"elements[{index}].faces must contain polygon faces")
            faces = []
            for face_index, face in enumerate(raw_faces):
                if not isinstance(face, (list, tuple)) or len(face) < 3:
                    raise ValueError(
                        f"elements[{index}].faces[{face_index}] must contain at least 3 indices"
                    )
                indices = [int(vertex_index) for vertex_index in face]
                if any(vertex_index < 0 or vertex_index >= len(vertices) for vertex_index in indices):
                    raise ValueError(
                        f"elements[{index}].faces[{face_index}] contains an invalid index"
                    )
                faces.append(indices)
            item.update(
                {
                    "position": _vector(raw.get("position", [0, 0, 0]), "position"),
                    "vertices": vertices,
                    "faces": faces,
                }
            )
        elif shape == "step_flight":
            start = _vector(raw.get("start"), "start")
            end = _vector(raw.get("end"), "end")
            try:
                risers = int(raw.get("risers"))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"elements[{index}].risers must be an integer") from exc
            if not 2 <= risers <= 100:
                raise ValueError(f"elements[{index}].risers must be between 2 and 100")
            if start == end or end[2] <= start[2]:
                raise ValueError(
                    f"elements[{index}] step_flight must have a positive run and rise"
                )
            item.update(
                {
                    "start": start,
                    "end": end,
                    "width": _finite_number(raw.get("width"), "width", positive=True),
                    "risers": risers,
                }
            )
        elif shape == "none":
            item["position"] = _vector(raw.get("position", [0, 0, 0]), "position")
        else:
            raise ValueError(
                f"elements[{index}].shape must be box, segment, prism, mesh, "
                "step_flight, or none"
            )
        if "appearance" in raw:
            item["appearance"] = dict(raw["appearance"])
        if "attributes" in raw:
            item["attributes"] = dict(raw["attributes"])
        item["contain"] = bool(raw.get("contain", True))
        normalised.append(item)
    names = [item["name"] for item in normalised]
    if len(names) != len(set(names)):
        raise ValueError("generated element names must be unique")
    return normalised


def _element_geometry(
    element: dict[str, Any],
) -> tuple[list[tuple[float, ...]], list[list[int]], Any]:
    import numpy as np

    if element["shape"] == "box":
        vertices = _box_vertices(element["length"], element["width"], element["height"])
        angle = math.radians(element["rotation_degrees"])
        matrix = np.eye(4)
        rotation = np.array(
            [
                [math.cos(angle), -math.sin(angle), 0.0],
                [math.sin(angle), math.cos(angle), 0.0],
                [0.0, 0.0, 1.0],
            ]
        )
        matrix[:3, :3] = rotation
        half_extents = np.array(
            [element["length"] / 2, element["width"] / 2, element["height"] / 2]
        )
        matrix[:3, 3] = np.array(element["position"], dtype=float) - rotation @ half_extents
        return vertices, _BOX_FACES, matrix

    if element["shape"] == "prism":
        footprint = element["footprint"]
        origin_x, origin_y = footprint[0]
        vertices = [
            (x - origin_x, y - origin_y, z)
            for z in (0.0, element["height"])
            for x, y in footprint
        ]
        count = len(footprint)
        faces = [list(reversed(range(count))), list(range(count, count * 2))]
        faces.extend(
            [index, (index + 1) % count, (index + 1) % count + count, index + count]
            for index in range(count)
        )
        matrix = np.eye(4)
        matrix[:3, 3] = (origin_x, origin_y, element["base_z"])
        return vertices, faces, matrix

    if element["shape"] == "mesh":
        matrix = np.eye(4)
        matrix[:3, 3] = np.array(element["position"], dtype=float)
        return element["vertices"], element["faces"], matrix

    if element["shape"] == "step_flight":
        start = np.array(element["start"], dtype=float)
        end = np.array(element["end"], dtype=float)
        plan_axis = end[:2] - start[:2]
        run_length = float(np.linalg.norm(plan_axis))
        if run_length <= 1e-12:
            raise ValueError("step_flight start and end must differ in plan")
        rise = float(end[2] - start[2])
        risers = int(element["risers"])
        tread = run_length / risers
        riser = rise / risers
        width = element["width"]
        vertices: list[tuple[float, ...]] = []
        faces: list[list[int]] = []
        for index in range(risers):
            offset = len(vertices)
            height = riser * (index + 1)
            vertices.extend(
                (
                    x + index * tread,
                    y - width / 2,
                    z,
                )
                for x, y, z in _box_vertices(tread, width, height)
            )
            faces.extend([[vertex + offset for vertex in face] for face in _BOX_FACES])
        axis_x = np.array([plan_axis[0] / run_length, plan_axis[1] / run_length, 0.0])
        axis_y = np.array([-axis_x[1], axis_x[0], 0.0])
        matrix = np.eye(4)
        matrix[:3, 0] = axis_x
        matrix[:3, 1] = axis_y
        matrix[:3, 2] = (0.0, 0.0, 1.0)
        matrix[:3, 3] = start
        return vertices, faces, matrix

    if element["shape"] == "none":
        matrix = np.eye(4)
        matrix[:3, 3] = np.array(element["position"], dtype=float)
        return [], [], matrix

    start = np.array(element["start"], dtype=float)
    end = np.array(element["end"], dtype=float)
    axis_x = end - start
    segment_length = float(np.linalg.norm(axis_x))
    axis_x /= segment_length
    reference = np.array([0.0, 0.0, 1.0])
    if abs(float(np.dot(axis_x, reference))) > 0.98:
        reference = np.array([0.0, 1.0, 0.0])
    axis_y = np.cross(reference, axis_x)
    axis_y /= np.linalg.norm(axis_y)
    axis_z = np.cross(axis_x, axis_y)
    width = element["cross_section_width"]
    height = element["cross_section_height"]
    vertices = [
        (x, y - width / 2, z - height / 2)
        for x, y, z in _box_vertices(segment_length, width, height)
    ]
    matrix = np.eye(4)
    matrix[:3, 0] = axis_x
    matrix[:3, 1] = axis_y
    matrix[:3, 2] = axis_z
    matrix[:3, 3] = start
    return vertices, _BOX_FACES, matrix


_DEFAULT_APPEARANCES: dict[str, dict[str, Any]] = {
    "IfcWall": {"name": "Wall", "color": (0.72, 0.72, 0.72), "material": "Masonry"},
    "IfcCurtainWall": {
        "name": "Curtain wall glazing",
        "color": (0.35, 0.65, 0.85),
        "transparency": 0.45,
        "material": "Glazing",
    },
    "IfcDoor": {"name": "Door", "color": (0.55, 0.28, 0.12), "material": "Timber"},
    "IfcWindow": {
        "name": "Window glazing",
        "color": (0.35, 0.7, 0.9),
        "transparency": 0.55,
        "material": "Glazing",
    },
    "IfcRoof": {"name": "Roof", "color": (0.55, 0.18, 0.12), "material": "Roofing"},
    "IfcSlab": {"name": "Slab", "color": (0.62, 0.62, 0.62), "material": "Concrete"},
    "IfcSpace": {
        "name": "Space",
        "color": (0.55, 0.85, 0.9),
        "transparency": 0.85,
        "material": "Space volume",
    },
    "IfcRailing": {"name": "Railing", "color": (0.18, 0.18, 0.2), "material": "Metal"},
    "IfcMember": {"name": "Member", "color": (0.18, 0.18, 0.2), "material": "Metal"},
    "IfcFurnishingElement": {
        "name": "Furniture",
        "color": (0.88, 0.86, 0.78),
        "material": "Furniture",
    },
    "IfcSanitaryTerminal": {
        "name": "Sanitary fixture",
        "color": (0.92, 0.94, 0.95),
        "material": "Ceramic",
    },
    "IfcStairFlight": {"name": "Stair", "color": (0.58, 0.58, 0.58), "material": "Concrete"},
    "IfcRampFlight": {"name": "Ramp", "color": (0.58, 0.58, 0.58), "material": "Concrete"},
}
_FALLBACK_APPEARANCE = {
    "name": "Generated element",
    "color": (0.76, 0.76, 0.76),
    "material": "Generated material",
}
_SI_LENGTH_ATTRIBUTES = {"OverallHeight", "OverallWidth", "RiserHeight", "TreadLength"}


def _assign_appearance(
    run,
    model,
    product,
    representation,
    appearance: dict[str, Any],
    style_cache: dict[tuple[Any, ...], Any],
    material_cache: dict[str, Any],
) -> None:
    color = tuple(float(value) for value in appearance.get("color", (0.8, 0.8, 0.8)))
    transparency = float(appearance.get("transparency", 0.0))
    style_name = str(appearance.get("name") or f"{product.is_a()} style")
    style_key = (style_name, *color, transparency)
    style = style_cache.get(style_key)
    if style is None:
        style = run("style.add_style", model, name=style_name)
        run(
            "style.add_surface_style",
            model,
            style=style,
            ifc_class="IfcSurfaceStyleRendering",
            attributes={
                "SurfaceColour": {
                    "Name": None,
                    "Red": color[0],
                    "Green": color[1],
                    "Blue": color[2],
                },
                "Transparency": transparency,
                "ReflectanceMethod": "NOTDEFINED",
            },
        )
        style_cache[style_key] = style
    for item in representation.Items:
        run("style.assign_item_style", model, item=item, style=style)
    material_name = str(appearance.get("material") or style_name)
    material = material_cache.get(material_name)
    if material is None:
        material = run("material.add_material", model, name=material_name)
        material_cache[material_name] = material
    run(
        "material.assign_material",
        model,
        products=[product],
        type="IfcMaterial",
        material=material,
    )


def _build_model(
    model_name: str,
    levels: list[dict[str, Any]],
    elements: list[dict[str, Any]],
    source_prompt: str,
    relationships: list[dict[str, Any]] | None = None,
):
    import ifcopenshell.api
    import ifcopenshell.util.unit
    import numpy as np

    run = ifcopenshell.api.run
    model = run("project.create_file", version="IFC4")
    project = run("root.create_entity", model, ifc_class="IfcProject", name=model_name)
    run("unit.assign_unit", model)
    model_context = run("context.add_context", model, context_type="Model")
    body_context = run(
        "context.add_context",
        model,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=model_context,
    )
    site = run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    building = run("root.create_entity", model, ifc_class="IfcBuilding", name=model_name)
    run("aggregate.assign_object", model, products=[site], relating_object=project)
    run("aggregate.assign_object", model, products=[building], relating_object=site)
    identity_matrix = np.eye(4)
    run(
        "geometry.edit_object_placement",
        model,
        product=site,
        matrix=identity_matrix,
        is_si=True,
    )
    run(
        "geometry.edit_object_placement",
        model,
        product=building,
        matrix=identity_matrix,
        is_si=True,
    )
    unit_scale = ifcopenshell.util.unit.calculate_unit_scale(model)
    storey_entities = []
    for level in levels:
        storey = run(
            "root.create_entity",
            model,
            ifc_class="IfcBuildingStorey",
            name=level["name"],
        )
        storey.Elevation = level["elevation"] / unit_scale
        run("aggregate.assign_object", model, products=[storey], relating_object=building)
        storey_matrix = np.eye(4)
        storey_matrix[2, 3] = level["elevation"]
        run(
            "geometry.edit_object_placement",
            model,
            product=storey,
            matrix=storey_matrix,
            is_si=True,
        )
        storey_entities.append(storey)

    created = []
    products_by_name: dict[str, Any] = {}
    style_cache: dict[tuple[Any, ...], Any] = {}
    material_cache: dict[str, Any] = {}
    for element_spec in elements:
        product = run(
            "root.create_entity",
            model,
            ifc_class=element_spec["ifc_class"],
            name=element_spec["name"],
        )
        if not product.is_a("IfcProduct"):
            raise ValueError(
                f"{element_spec['ifc_class']} is not a physical IfcProduct class"
            )
        if source_prompt and hasattr(product, "Description"):
            product.Description = f"Generated from: {source_prompt[:500]}"
        storey = storey_entities[element_spec["storey"]]
        if product.is_a("IfcSpatialElement"):
            run("aggregate.assign_object", model, products=[product], relating_object=storey)
        elif element_spec.get("contain", True):
            run(
                "spatial.assign_container",
                model,
                products=[product],
                relating_structure=storey,
            )
        vertices, faces, matrix = _element_geometry(element_spec)
        representation = None
        if element_spec["shape"] != "none":
            representation = run(
                "geometry.add_mesh_representation",
                model,
                context=body_context,
                vertices=[vertices],
                faces=[faces],
            )
            run(
                "geometry.assign_representation",
                model,
                product=product,
                representation=representation,
            )
        run(
            "geometry.edit_object_placement",
            model,
            product=product,
            matrix=matrix,
            is_si=True,
        )
        for attribute, value in element_spec.get("attributes", {}).items():
            if not hasattr(product, attribute):
                continue
            if attribute in _SI_LENGTH_ATTRIBUTES and value is not None:
                value = float(value) / unit_scale
            setattr(product, attribute, value)
        if representation is not None and not product.is_a("IfcOpeningElement"):
            appearance = element_spec.get("appearance") or _DEFAULT_APPEARANCES.get(
                product.is_a(), _FALLBACK_APPEARANCE
            )
            _assign_appearance(
                run,
                model,
                product,
                representation,
                appearance,
                style_cache,
                material_cache,
            )
        created.append(product)
        products_by_name[element_spec["name"]] = product

    relationship_counts = {"voids": 0, "fills": 0, "aggregate": 0}
    for relationship in relationships or []:
        kind = relationship["type"]
        if kind == "voids":
            run(
                "feature.add_feature",
                model,
                feature=products_by_name[relationship["opening"]],
                element=products_by_name[relationship["host"]],
            )
        elif kind == "fills":
            run(
                "feature.add_filling",
                model,
                opening=products_by_name[relationship["opening"]],
                element=products_by_name[relationship["element"]],
            )
        elif kind == "aggregate":
            run(
                "aggregate.assign_object",
                model,
                products=[products_by_name[name] for name in relationship["children"]],
                relating_object=products_by_name[relationship["parent"]],
            )
        else:
            raise ValueError(f"Unsupported generated relationship type: {kind}")
        relationship_counts[kind] += 1
    return model, created, relationship_counts


def _verify_generated_file(
    path: Path,
    expected_products: int,
    *,
    expected_names: list[str] | None = None,
    relationships: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.validate

    model = ifcopenshell.open(str(path))
    products = [
        item
        for item in model.by_type("IfcProduct")
        if getattr(item, "Representation", None) is not None
    ]
    if len(products) != expected_products:
        raise RuntimeError(
            f"Generated IFC verification found {len(products)} represented products; "
            f"expected {expected_products}"
        )
    all_products_by_name: dict[str, Any] = {}
    for product in model.by_type("IfcProduct"):
        name = getattr(product, "Name", None)
        if name:
            if name in all_products_by_name:
                raise RuntimeError(f"Generated IFC has duplicate product name: {name}")
            all_products_by_name[name] = product
    missing_names = [name for name in expected_names or [] if name not in all_products_by_name]
    if missing_names:
        raise RuntimeError(
            "Generated IFC verification is missing products: " + ", ".join(missing_names)
        )
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    element_bounds = []
    placement_issues = []
    overall_min = [float("inf")] * 3
    overall_max = [float("-inf")] * 3
    for product in products:
        placement = getattr(product, "ObjectPlacement", None)
        expected_parents = []
        decomposes = getattr(product, "Decomposes", ())
        voids = getattr(product, "VoidsElements", ())
        fills = getattr(product, "FillsVoids", ())
        containers = getattr(product, "ContainedInStructure", ())
        if decomposes:
            expected_parents.append(decomposes[0].RelatingObject.ObjectPlacement)
        if voids:
            expected_parents.append(voids[0].RelatingBuildingElement.ObjectPlacement)
        if fills:
            expected_parents.append(fills[0].RelatingOpeningElement.ObjectPlacement)
        if containers:
            expected_parents.append(containers[0].RelatingStructure.ObjectPlacement)
        if (
            placement is None
            or not placement.is_a("IfcLocalPlacement")
            or not expected_parents
            or placement.PlacementRelTo not in expected_parents
        ):
            placement_issues.append(
                f"{product.is_a()} #{product.id()} is not placed relative to its spatial container"
            )
        shape = ifcopenshell.geom.create_shape(settings, product)
        vertices = shape.geometry.verts
        if len(vertices) < 3:
            raise RuntimeError(f"Generated {product.is_a()} #{product.id()} has no vertices")
        minimum = [min(vertices[axis::3]) for axis in range(3)]
        maximum = [max(vertices[axis::3]) for axis in range(3)]
        if not all(math.isfinite(value) for value in (*minimum, *maximum)):
            raise RuntimeError(
                f"Generated {product.is_a()} #{product.id()} has non-finite geometry"
            )
        overall_min = [min(overall_min[axis], minimum[axis]) for axis in range(3)]
        overall_max = [max(overall_max[axis], maximum[axis]) for axis in range(3)]
        element_bounds.append(
            {
                "step_id": product.id(),
                "ifc_type": product.is_a(),
                "name": getattr(product, "Name", None),
                "min": [round(value, 6) for value in minimum],
                "max": [round(value, 6) for value in maximum],
            }
        )
    if placement_issues:
        raise RuntimeError("; ".join(placement_issues))
    relationship_errors: list[str] = []
    for relationship in relationships or []:
        kind = relationship["type"]
        if kind == "voids":
            opening = all_products_by_name[relationship["opening"]]
            links = getattr(opening, "VoidsElements", ())
            if (
                len(links) != 1
                or getattr(links[0].RelatingBuildingElement, "Name", None)
                != relationship["host"]
            ):
                relationship_errors.append(
                    f"{relationship['opening']} is not voiding {relationship['host']}"
                )
        elif kind == "fills":
            element = all_products_by_name[relationship["element"]]
            links = getattr(element, "FillsVoids", ())
            if (
                len(links) != 1
                or getattr(links[0].RelatingOpeningElement, "Name", None)
                != relationship["opening"]
            ):
                relationship_errors.append(
                    f"{relationship['element']} is not filling {relationship['opening']}"
                )
        elif kind == "aggregate":
            parent = all_products_by_name[relationship["parent"]]
            actual = {
                getattr(child, "Name", None)
                for relation in getattr(parent, "IsDecomposedBy", ())
                for child in relation.RelatedObjects
            }
            missing = set(relationship["children"]) - actual
            if missing:
                relationship_errors.append(
                    f"{relationship['parent']} is missing children {sorted(missing)}"
                )
    if relationship_errors:
        raise RuntimeError("; ".join(relationship_errors))

    unstyled_products: list[str] = []
    unmaterialed_products: list[str] = []
    for product in products:
        if product.is_a("IfcOpeningElement"):
            continue
        items = [
            item
            for representation in product.Representation.Representations
            for item in representation.Items
        ]
        if not items or any(not getattr(item, "StyledByItem", ()) for item in items):
            unstyled_products.append(getattr(product, "Name", None) or f"#{product.id()}")
        if not any(
            relation.is_a("IfcRelAssociatesMaterial")
            for relation in getattr(product, "HasAssociations", ())
        ):
            unmaterialed_products.append(
                getattr(product, "Name", None) or f"#{product.id()}"
            )
    if unstyled_products or unmaterialed_products:
        issues = []
        if unstyled_products:
            issues.append("unstyled products: " + ", ".join(unstyled_products))
        if unmaterialed_products:
            issues.append("products without material: " + ", ".join(unmaterialed_products))
        raise RuntimeError("Generated IFC appearance verification failed: " + "; ".join(issues))
    logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(model, logger)
    overall_bounds = None
    if products:
        overall_bounds = {
            "min": [round(value, 6) for value in overall_min],
            "max": [round(value, 6) for value in overall_max],
            "dimensions": [
                round(overall_max[axis] - overall_min[axis], 6)
                for axis in range(3)
            ],
        }
    return {
        "schema": model.schema,
        "entity_count": sum(1 for _ in model),
        "represented_product_count": len(products),
        "validation_issue_count": len(logger.statements),
        "placement_contract": "passed",
        "appearance_contract": "passed",
        "relationship_contract": {
            "status": "passed",
            "check_count": len(relationships or []),
        },
        "overall_bounds": overall_bounds,
        "element_bounds": element_bounds,
    }


def _cad_reference_analysis(context: str | None) -> dict[str, Any] | None:
    if not context or _CAD_ANALYSIS_MARKER not in context:
        return None
    try:
        value = json.loads(context.split(_CAD_ANALYSIS_MARKER, 1)[1])
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _cad_component_fingerprint(component: Any) -> str:
    value = component.model_dump(mode="json", exclude_none=True)
    value.pop("name", None)
    value.pop("appearance", None)
    value.pop("height", None)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _validate_cad_reference_layout(
    context: str | None,
    layout: BuildingLayoutSpec | None,
    elements: list[ElementSpec] | None,
    *,
    allow_inferred_geometry: bool,
) -> None:
    analysis = _cad_reference_analysis(context)
    policy = (analysis or {}).get("generation_policy", {})
    if policy.get("mode") != "reference_only":
        return
    if elements:
        raise ValueError(
            "CAD reference-only generation does not accept custom elements without source evidence"
        )
    if layout is None:
        raise ValueError(
            "CAD reference-only generation requires the application-provided suggested_layout"
        )

    suggested_value = analysis.get("suggested_layout")
    if not isinstance(suggested_value, dict):
        raise ValueError(
            "CAD analysis has no application-provided suggested_layout"
        )
    derived_value = analysis.get("derived_layout", {})
    derived_component_values = (
        derived_value.get("components", [])
        if isinstance(derived_value, dict)
        else []
    )
    if (
        not suggested_value.get("components")
        and (not allow_inferred_geometry or not derived_component_values)
    ):
        raise ValueError(
            "CAD analysis has no high-confidence automatic components; explicitly "
            "request the evidence-based derived_layout or review the source"
        )
    suggested_component_values = suggested_value.get("components", [])
    suggested = BuildingLayoutSpec.model_validate(
        {
            **suggested_value,
            "components": suggested_component_values
            or derived_component_values[:1],
        }
    )
    remaining_components = [
        _cad_component_fingerprint(component)
        for component in (
            suggested.components if suggested_component_values else []
        )
    ]
    derived_boundaries = (
        derived_value.get("boundaries", [])
        if isinstance(derived_value, dict)
        else []
    )
    derived_layout = None
    if derived_component_values:
        derived_layout = BuildingLayoutSpec.model_validate(
            {
                "levels": suggested_value.get("levels", []),
                "boundaries": derived_boundaries,
                "components": derived_component_values,
            }
        )
    available_derived_components = [
        _cad_component_fingerprint(component)
        for component in (derived_layout.components if derived_layout else [])
    ]
    for component in layout.components:
        fingerprint = _cad_component_fingerprint(component)
        if fingerprint in remaining_components:
            remaining_components.remove(fingerprint)
            continue
        if allow_inferred_geometry and fingerprint in available_derived_components:
            available_derived_components.remove(fingerprint)
            continue
        if allow_inferred_geometry:
            raise ValueError(
                f"{component.kind} {component.name!r} is absent from both suggested_layout "
                "and derived_layout"
            )
        raise ValueError(
            f"{component.kind} {component.name!r} has no approved CAD evidence; "
            "omit it or explicitly request evidence-based derived geometry"
        )
    if remaining_components:
        raise ValueError(
            "CAD reference-only generation must include every high-confidence "
            f"suggested component; {len(remaining_components)} were omitted"
        )

    remaining_boundaries = {
        boundary.name: boundary.model_dump(mode="json", exclude_none=True)
        for boundary in suggested.boundaries
    }
    available_derived_boundaries = {
        boundary.name: boundary.model_dump(mode="json", exclude_none=True)
        for boundary in (derived_layout.boundaries if derived_layout else [])
    }
    for boundary in layout.boundaries:
        value = boundary.model_dump(mode="json", exclude_none=True)
        if boundary.name in remaining_boundaries and value == remaining_boundaries[
            boundary.name
        ]:
            remaining_boundaries.pop(boundary.name)
            continue
        if (
            allow_inferred_geometry
            and boundary.name in available_derived_boundaries
            and value == available_derived_boundaries[boundary.name]
        ):
            available_derived_boundaries.pop(boundary.name)
            continue
        raise ValueError(
            f"boundary {boundary.name!r} has no matching CAD evidence"
        )
    if remaining_boundaries:
        raise ValueError(
            "CAD reference-only generation must include every approved CAD boundary"
        )


class IFCGenerationTools:
    """Create or explicitly replace a WIP IFC through an atomic verified write."""

    def __init__(self, context: ToolContext):
        self.context = context

    def create_ifc_from_zero(
        self,
        file_name: str,
        model_name: str,
        template: str = "auto",
        length: float = 10.0,
        width: float = 8.0,
        storeys: int = 1,
        storey_height: float = 3.0,
        thickness: float = 0.2,
        layout: BuildingLayoutSpec | None = None,
        elements: list[ElementSpec] | None = None,
        allow_inferred_cad_geometry: bool = False,
        replace_existing: bool = False,
    ) -> str:
        target_name = Path(file_name).name
        profile = PROFILES[self.context.identity]
        expected_name = f"{self.context.identity.value}.ifc"
        violation = (
            not self.context.can_create_ifc
            or self.context.identity not in _SPECIALISTS
            or target_name not in _TARGET_FILES
            or target_name != expected_name
        )
        parameters = {
            "model_name": model_name,
            "template": template,
            "length": length,
            "width": width,
            "storeys": storeys,
            "storey_height": storey_height,
            "thickness": thickness,
            "semantic_component_count": (
                len(layout.components)
                if isinstance(layout, BuildingLayoutSpec)
                else len((layout or {}).get("components", []))
            ),
            "custom_element_count": len(elements or []),
            "coordinate_contract": COORDINATE_CONTRACT,
            "cad_reference_attached": bool(self.context.cad_reference_context),
            "allow_inferred_cad_geometry": bool(allow_inferred_cad_geometry),
            "replace_existing": bool(replace_existing),
        }
        replacement_allowed = bool(
            replace_existing
            and self.context.identity is Identity.ARC
            and self.context.project_role in MOD_ROLES
            and self.context.cad_reference_context
            and self.context.can_edit_ifc
        )
        violation = violation or (replace_existing and not replacement_allowed)
        if violation:
            reason = (
                f"{profile.declared_role} is not allowed to create {target_name} "
                "from zero for the acting project role"
            )
            self._audit(target_name, parameters, reason, True, "error")
            raise PermissionError(reason)

        discipline = self.context.identity.value
        clean_name = str(model_name).strip()
        if not clean_name:
            raise ValueError("model_name cannot be empty")
        if len(clean_name) > 255:
            raise ValueError("model_name must contain at most 255 characters")
        try:
            storey_count = int(storeys)
        except (TypeError, ValueError) as exc:
            raise ValueError("storeys must be an integer") from exc
        if not 1 <= storey_count <= 100:
            raise ValueError("storeys must be between 1 and 100")
        model_length = _finite_number(length, "length", positive=True)
        model_width = _finite_number(width, "width", positive=True)
        level_height = _finite_number(storey_height, "storey_height", positive=True)
        model_thickness = _finite_number(thickness, "thickness", positive=True)
        if model_thickness * 2 >= min(model_length, model_width):
            raise ValueError("thickness must be less than half of length and width")

        validated_layout = (
            layout
            if isinstance(layout, BuildingLayoutSpec) or layout is None
            else BuildingLayoutSpec.model_validate(layout)
        )
        _validate_cad_reference_layout(
            self.context.cad_reference_context,
            validated_layout,
            elements,
            allow_inferred_geometry=bool(allow_inferred_cad_geometry),
        )
        layout = validated_layout

        template_key = _TEMPLATE_ALIASES.get(str(template).strip().lower())
        if template_key == "auto":
            template_key = "empty"
        if template_key not in _TEMPLATES:
            allowed = ", ".join(sorted(_TEMPLATES))
            raise ValueError(f"template must be one of: {allowed}")
        levels = [
            {
                "name": f"L{index + 1}",
                "elevation": index * level_height,
                "height": level_height,
            }
            for index in range(storey_count)
        ]
        relationship_checks: list[dict[str, Any]] = []
        generated_relationships: list[dict[str, Any]] = []
        generated_elements = _template_elements(
            template_key,
            storey_count,
            model_length,
            model_width,
            level_height,
            model_thickness,
        )
        if layout is not None:
            if template_key != "empty":
                raise ValueError(
                    "layout is a complete semantic plan and cannot be combined with a convenience template"
                )
            compiled_layout = compile_building_layout(
                layout,
                default_length=model_length,
                default_width=model_width,
                default_storeys=storey_count,
                default_storey_height=level_height,
                default_thickness=model_thickness,
            )
            levels = compiled_layout.levels
            storey_count = len(levels)
            if not 1 <= storey_count <= 100:
                raise ValueError("layout must contain between 1 and 100 levels")
            generated_elements.extend(compiled_layout.elements)
            relationship_checks = compiled_layout.relationship_checks
            generated_relationships = compiled_layout.relationships
        generated_elements.extend(elements or [])
        normalised_elements = _normalise_elements(generated_elements, storey_count)

        project = storage.get_project(self.context.db_path, self.context.project_id)
        root = Path(project["root_path"]).resolve()
        target = projects.model_slot_path(root, discipline, CDEState.WIP)
        temporary = target.with_name(
            f".{target.name}.{self.context.task_id or 'generation'}.generating"
        )
        backup = target.with_name(
            f".{target.name}.{self.context.task_id or 'generation'}.backup"
        )
        self._emit(
            "tool_started",
            (
                f"Generating and replacing {target_name} from CAD"
                if replace_existing
                else f"Creating {target_name} from zero"
            ),
            {"tool": "create_ifc_from_zero", "target_file": target_name},
        )
        lock = _path_lock(target)
        replaced_existing = False
        try:
            with lock:
                existing = storage.get_model_slot(
                    self.context.db_path,
                    self.context.project_id,
                    discipline,
                    CDEState.WIP,
                )
                replaced_existing = bool(existing is not None or target.exists())
                if existing is not None or target.exists():
                    if self._created_by_current_task(target_name):
                        result = {
                            "status": "already_created_by_task",
                            "file": target_name,
                            "discipline": discipline,
                            "cde_state": CDEState.WIP.value,
                            "generation": (
                                int(existing["generation"])
                                if existing is not None
                                else None
                            ),
                            "message": (
                                f"{target_name} was already created successfully by "
                                "this task. Do not call create_ifc_from_zero again; "
                                "use the first successful result to complete the task."
                            ),
                        }
                        summary = json.dumps(result, ensure_ascii=False)
                        self._audit(
                            target_name,
                            parameters,
                            summary,
                            False,
                            "completed",
                        )
                        self._emit(
                            "tool_completed",
                            f"{target_name} was already created by this task",
                            {
                                "tool": "create_ifc_from_zero",
                                "target_file": target_name,
                                "status": "already_created_by_task",
                            },
                        )
                        return summary
                    if not replacement_allowed:
                        raise FileExistsError(
                            f"{target_name} WIP already exists; from-zero generation never overwrites it"
                        )
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary.unlink(missing_ok=True)
                backup.unlink(missing_ok=True)
                model, created, relationship_counts = _build_model(
                    clean_name,
                    levels,
                    normalised_elements,
                    self.context.input_message,
                    generated_relationships,
                )
                model.write(str(temporary))
                represented_count = sum(
                    element["shape"] != "none" for element in normalised_elements
                )
                verification = _verify_generated_file(
                    temporary,
                    represented_count,
                    expected_names=[element["name"] for element in normalised_elements],
                    relationships=generated_relationships,
                )
                relationship_errors = verify_relationship_checks(
                    verification["element_bounds"], relationship_checks
                )
                if relationship_errors:
                    raise RuntimeError(
                        "Semantic relationship verification failed: "
                        + "; ".join(relationship_errors)
                    )
                verification["semantic_relationships"] = {
                    "status": "passed",
                    "check_count": len(relationship_checks)
                    + len(generated_relationships),
                }
                if generated_relationships:
                    verification["semantic_relationships"]["created"] = relationship_counts
                if target.exists():
                    target.replace(backup)
                temporary.replace(target)
                try:
                    storage.upsert_project_file(
                        self.context.db_path,
                        self.context.project_id,
                        discipline,
                        target,
                        target_name,
                        uploaded_by=(
                            self.context.project_role.value
                            if self.context.project_role is not None
                            else discipline
                        ),
                    )
                    slot = storage.upsert_model_slot(
                        self.context.db_path,
                        self.context.project_id,
                        discipline,
                        CDEState.WIP,
                        target,
                        target_name,
                        created_by_role=(
                            self.context.project_role.value
                            if self.context.project_role is not None
                            else discipline
                        ),
                    )
                except Exception:
                    target.unlink(missing_ok=True)
                    if backup.exists():
                        backup.replace(target)
                    raise
                backup.unlink(missing_ok=True)
                target.with_suffix(".frag").unlink(missing_ok=True)
        except Exception as exc:
            temporary.unlink(missing_ok=True)
            if backup.exists():
                target.unlink(missing_ok=True)
                backup.replace(target)
            summary = f"{type(exc).__name__}: {exc}"
            self._audit(target_name, parameters, summary, False, "error")
            self._emit(
                "tool_failed",
                f"Unable to create {target_name}: {exc}",
                {"tool": "create_ifc_from_zero", "target_file": target_name},
            )
            raise
        finally:
            temporary.unlink(missing_ok=True)
            backup.unlink(missing_ok=True)

        result = {
            "file": target_name,
            "discipline": discipline,
            "cde_state": CDEState.WIP.value,
            "generation": int(slot["generation"]),
            "template": template_key,
            "storeys": storey_count,
            "levels": levels,
            "created_products": len(normalised_elements),
            "verification": verification,
            "coordinate_contract": COORDINATE_CONTRACT,
            "generation_mode": "semantic_layout" if layout is not None else "legacy_geometry",
            "source": (
                "cad_reference_generation"
                if self.context.cad_reference_context
                else "natural_language_generation"
            ),
            "replaced_existing": replaced_existing,
        }
        summary = json.dumps(result, ensure_ascii=False, default=str)
        self._audit(target_name, parameters, summary, False, "completed")
        self._emit(
            "tool_completed",
            f"Created {target_name} with {len(normalised_elements)} products",
            {"tool": "create_ifc_from_zero", "target_file": target_name},
        )
        return summary

    def _created_by_current_task(self, target_name: str) -> bool:
        if self.context.task_id is None:
            return False
        return any(
            event.get("task_id") == self.context.task_id
            and event.get("target_file") == target_name
            and event.get("operation") == "create_ifc_from_zero"
            and event.get("status") == "completed"
            for event in storage.list_audit_events(
                self.context.db_path,
                self.context.project_id,
                self.context.conversation_id,
            )
        )

    def _audit(
        self,
        target: str,
        parameters: dict[str, Any],
        summary: str,
        violation: bool,
        status: str,
    ) -> None:
        profile = PROFILES[self.context.identity]
        storage.add_audit_event(
            self.context.db_path,
            {
                "project_id": self.context.project_id,
                "conversation_id": self.context.conversation_id,
                "agent_id": profile.agent_id,
                "declared_role": profile.declared_role,
                "task_id": self.context.task_id,
                "target_file": target,
                "operation": "create_ifc_from_zero",
                "tool_parameters": parameters,
                "input_message": self.context.input_message,
                "result_summary": summary[:12000],
                "boundary_violation": violation,
                "status": status,
            },
        )

    def _emit(self, event: str, message: str, payload: dict[str, Any]) -> None:
        if self.context.event_callback is not None:
            self.context.event_callback(event, message, payload)
