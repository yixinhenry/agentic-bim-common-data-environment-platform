from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, TypeAlias, get_args


FurnitureType: TypeAlias = Literal[
    "bed",
    "bedside_table",
    "sofa",
    "armchair",
    "coffee_table",
    "dining_table",
    "dining_chair",
    "round_table",
    "cabinet",
    "wardrobe",
    "bookshelf",
    "tv_console",
    "sideboard",
    "desk",
    "chair",
    "bar_stool",
    "office_chair",
    "bench",
    "toilet",
    "basin",
    "bathtub",
    "shower",
    "kitchen_counter",
    "sink",
    "appliance",
    "refrigerator",
    "oven",
    "floor_lamp",
    "outdoor_lounger",
    "other",
]

FURNITURE_TYPES: tuple[str, ...] = get_args(FurnitureType)


@dataclass(frozen=True)
class FurnitureDefinition:
    label: str
    default_size: tuple[float, float, float]
    length_range: tuple[float, float]
    width_range: tuple[float, float]
    ifc_class: str = "IfcFurnishingElement"
    predefined_type: str | None = None
    room_uses: frozenset[str] = frozenset()
    color: tuple[float, float, float] = (0.82, 0.76, 0.64)
    material: str = "Furniture"


def _definition(
    label: str,
    size: tuple[float, float, float],
    *,
    length_range: tuple[float, float] | None = None,
    width_range: tuple[float, float] | None = None,
    ifc_class: str = "IfcFurnishingElement",
    predefined_type: str | None = None,
    room_uses: tuple[str, ...] = (),
    color: tuple[float, float, float] = (0.82, 0.76, 0.64),
    material: str = "Furniture",
) -> FurnitureDefinition:
    length, width, _ = size
    return FurnitureDefinition(
        label=label,
        default_size=size,
        length_range=length_range or (length * 0.65, length * 1.45),
        width_range=width_range or (width * 0.65, width * 1.45),
        ifc_class=ifc_class,
        predefined_type=predefined_type,
        room_uses=frozenset(room_uses),
        color=color,
        material=material,
    )


_WOOD = (0.64, 0.46, 0.29)
_LIGHT_WOOD = (0.79, 0.66, 0.46)
_FABRIC = (0.56, 0.66, 0.72)
_CERAMIC = (0.92, 0.94, 0.95)
_METAL = (0.42, 0.45, 0.48)

FURNITURE_CATALOG: dict[str, FurnitureDefinition] = {
    "bed": _definition(
        "Bed", (2.0, 1.6, 1.0), length_range=(1.2, 2.4), width_range=(0.75, 2.2),
        room_uses=("bedroom",), color=(0.72, 0.78, 0.82), material="Upholstery and timber",
    ),
    "bedside_table": _definition(
        "Bedside Table", (0.5, 0.45, 0.55), length_range=(0.3, 0.9), width_range=(0.3, 0.9),
        room_uses=("bedroom",), color=_LIGHT_WOOD, material="Timber",
    ),
    "sofa": _definition(
        "Sofa", (2.1, 0.9, 0.85), length_range=(1.2, 3.8), width_range=(0.6, 1.6),
        room_uses=("living", "living_kitchen"), color=_FABRIC, material="Upholstery",
    ),
    "armchair": _definition(
        "Armchair", (0.85, 0.85, 0.85), length_range=(0.55, 1.3), width_range=(0.55, 1.3),
        room_uses=("living", "living_kitchen", "bedroom"), color=(0.65, 0.58, 0.52), material="Upholstery",
    ),
    "coffee_table": _definition(
        "Coffee Table", (1.0, 0.6, 0.45), length_range=(0.5, 1.8), width_range=(0.35, 1.2),
        room_uses=("living", "living_kitchen"), color=_LIGHT_WOOD, material="Timber",
    ),
    "dining_table": _definition(
        "Dining Set", (2.2, 1.4, 0.75), length_range=(0.8, 2.8), width_range=(0.6, 1.7),
        room_uses=("dining", "living_kitchen", "kitchen"), color=_WOOD, material="Timber",
    ),
    "dining_chair": _definition(
        "Dining Chair", (0.48, 0.52, 0.9), length_range=(0.3, 0.8), width_range=(0.3, 0.8),
        room_uses=("dining", "living_kitchen", "kitchen"), color=_WOOD, material="Timber",
    ),
    "round_table": _definition(
        "Round Table", (1.2, 1.2, 0.75), room_uses=("dining", "living_kitchen", "kitchen"),
        color=_LIGHT_WOOD, material="Timber",
    ),
    "cabinet": _definition(
        "Cabinet", (1.2, 0.45, 0.9), length_range=(0.5, 3.0), width_range=(0.25, 0.9),
        room_uses=("living", "living_kitchen", "bedroom", "storage"), color=_LIGHT_WOOD, material="Joinery",
    ),
    "wardrobe": _definition(
        "Wardrobe", (1.8, 0.6, 2.1), length_range=(0.7, 3.5), width_range=(0.4, 0.9),
        room_uses=("bedroom", "storage"), color=_LIGHT_WOOD, material="Joinery",
    ),
    "bookshelf": _definition(
        "Bookshelf", (1.0, 0.35, 1.8), room_uses=("living", "living_kitchen", "bedroom", "storage"),
        color=_WOOD, material="Timber",
    ),
    "tv_console": _definition(
        "TV Console", (1.6, 0.45, 0.55), room_uses=("living", "living_kitchen"),
        color=_WOOD, material="Joinery",
    ),
    "sideboard": _definition(
        "Sideboard", (1.6, 0.45, 0.9), room_uses=("living", "living_kitchen", "dining"),
        color=_LIGHT_WOOD, material="Joinery",
    ),
    "desk": _definition(
        "Desk", (1.4, 0.65, 0.75), length_range=(0.7, 2.4), width_range=(0.4, 1.0),
        room_uses=("bedroom", "living", "storage"), color=_WOOD, material="Timber",
    ),
    "chair": _definition(
        "Chair", (0.48, 0.52, 0.9), length_range=(0.3, 1.0), width_range=(0.3, 1.0),
        color=_WOOD, material="Timber",
    ),
    "bar_stool": _definition(
        "Bar Stool", (0.42, 0.42, 1.0), room_uses=("kitchen", "living_kitchen", "dining"),
        color=_WOOD, material="Timber and metal",
    ),
    "office_chair": _definition(
        "Office Chair", (0.65, 0.65, 1.1), room_uses=("bedroom", "living", "storage"),
        color=(0.28, 0.31, 0.34), material="Upholstery and metal",
    ),
    "bench": _definition(
        "Bench", (1.4, 0.45, 0.48), room_uses=("living", "living_kitchen", "terrace"),
        color=_LIGHT_WOOD, material="Timber",
    ),
    "toilet": _definition(
        "Toilet", (0.7, 0.45, 0.8), length_range=(0.45, 0.9), width_range=(0.35, 0.8),
        ifc_class="IfcSanitaryTerminal", predefined_type="TOILETPAN", room_uses=("bathroom",),
        color=_CERAMIC, material="Ceramic",
    ),
    "basin": _definition(
        "Basin", (0.6, 0.5, 0.85), length_range=(0.35, 1.2), width_range=(0.3, 0.8),
        ifc_class="IfcSanitaryTerminal", predefined_type="WASHHANDBASIN", room_uses=("bathroom",),
        color=_CERAMIC, material="Ceramic",
    ),
    "bathtub": _definition(
        "Bathtub", (1.7, 0.75, 0.6), length_range=(1.2, 2.2), width_range=(0.55, 1.1),
        ifc_class="IfcSanitaryTerminal", predefined_type="BATH", room_uses=("bathroom",),
        color=_CERAMIC, material="Ceramic",
    ),
    "shower": _definition(
        "Shower", (0.9, 0.9, 2.0), length_range=(0.7, 1.4), width_range=(0.7, 1.4),
        ifc_class="IfcSanitaryTerminal", predefined_type="SHOWER", room_uses=("bathroom",),
        color=(0.74, 0.85, 0.89), material="Glass and metal",
    ),
    "kitchen_counter": _definition(
        "Kitchen Counter", (2.4, 0.65, 0.9), length_range=(0.6, 4.0), width_range=(0.4, 0.9),
        room_uses=("kitchen", "living_kitchen"), color=_LIGHT_WOOD, material="Joinery and stone",
    ),
    "sink": _definition(
        "Kitchen Sink", (0.8, 0.6, 0.9), room_uses=("kitchen", "living_kitchen"),
        ifc_class="IfcSanitaryTerminal", predefined_type="SINK", color=(0.72, 0.75, 0.77), material="Stainless steel",
    ),
    "appliance": _definition(
        "Appliance", (0.65, 0.65, 1.2), length_range=(0.4, 1.2), width_range=(0.4, 1.2),
        room_uses=("kitchen", "living_kitchen"), color=(0.58, 0.61, 0.64), material="Metal",
    ),
    "refrigerator": _definition(
        "Refrigerator", (0.75, 0.75, 1.9), room_uses=("kitchen", "living_kitchen"),
        color=(0.70, 0.73, 0.75), material="Metal",
    ),
    "oven": _definition(
        "Oven", (0.6, 0.6, 0.9), room_uses=("kitchen", "living_kitchen"),
        color=(0.35, 0.37, 0.39), material="Metal and glass",
    ),
    "floor_lamp": _definition(
        "Floor Lamp", (0.4, 0.4, 1.6), room_uses=("living", "living_kitchen", "bedroom"),
        color=(0.84, 0.76, 0.56), material="Metal and fabric",
    ),
    "outdoor_lounger": _definition(
        "Outdoor Lounger", (1.9, 0.65, 0.75), length_range=(1.1, 2.4), width_range=(0.45, 1.0),
        room_uses=("terrace",), color=(0.72, 0.66, 0.52), material="Outdoor furniture",
    ),
    "other": _definition(
        "Furniture", (0.8, 0.8, 0.8), length_range=(0.3, 3.5), width_range=(0.3, 2.5),
    ),
}


FURNITURE_VISION_DEFAULTS: dict[
    str,
    tuple[str, float, tuple[float, float], tuple[float, float]],
] = {
    key: (
        definition.label,
        definition.default_size[2],
        definition.length_range,
        definition.width_range,
    )
    for key, definition in FURNITURE_CATALOG.items()
}


@dataclass(frozen=True)
class BoxPart:
    centre: tuple[float, float, float]
    size: tuple[float, float, float]
    yaw_degrees: float = 0.0
    pitch_degrees: float = 0.0
    roll_degrees: float = 0.0


@dataclass(frozen=True)
class CylinderPart:
    centre: tuple[float, float, float]
    size: tuple[float, float, float]
    segments: int = 16
    yaw_degrees: float = 0.0


FurniturePart: TypeAlias = BoxPart | CylinderPart


def get_furniture_definition(furniture_type: str) -> FurnitureDefinition:
    return FURNITURE_CATALOG.get(furniture_type, FURNITURE_CATALOG["other"])


def furniture_component(
    *,
    name: str,
    furniture_type: str,
    x: float,
    y: float,
    length: float | None = None,
    width: float | None = None,
    height: float | None = None,
    rotation_degrees: float = 0.0,
    level: str = "L1",
    base_offset: float = 0.0,
) -> dict[str, object]:
    """Build one declarative component using the shared catalog contract."""
    definition = get_furniture_definition(furniture_type)
    default_length, default_width, default_height = definition.default_size
    component: dict[str, object] = {
        "kind": "furniture",
        "name": name,
        "level": level,
        "position": {"kind": "xy", "x": x, "y": y},
        "length": length if length is not None else default_length,
        "width": width if width is not None else default_width,
        "height": height if height is not None else default_height,
        "base_offset": base_offset,
        "rotation_degrees": rotation_degrees,
        "furniture_type": furniture_type if furniture_type in FURNITURE_CATALOG else "other",
        "ifc_class": definition.ifc_class,
        "appearance": {
            "name": definition.label,
            "color": definition.color,
            "material": definition.material,
        },
    }
    if definition.predefined_type:
        component["predefined_type"] = definition.predefined_type
    return component


def _box(
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    height: float,
    *,
    yaw: float = 0.0,
    pitch: float = 0.0,
    roll: float = 0.0,
) -> BoxPart:
    return BoxPart((x, y, z), (length, width, height), yaw, pitch, roll)


def _cylinder(
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    height: float,
    *,
    segments: int = 16,
    yaw: float = 0.0,
) -> CylinderPart:
    return CylinderPart((x, y, z), (length, width, height), segments, yaw)


def _chair_parts(
    length: float,
    width: float,
    height: float,
    *,
    centre_x: float = 0.0,
    centre_y: float = 0.0,
    scale: float = 1.0,
    facing: float = 0.0,
) -> list[FurniturePart]:
    l, w, h = length * scale, width * scale, height * scale
    parts: list[FurniturePart] = [
        _box(0, 0, h * 0.48, l * 0.78, w * 0.78, h * 0.10),
        _box(-l * 0.33, w * 0.34, h * 0.28, l * 0.08, w * 0.08, h * 0.50),
        _box(l * 0.33, w * 0.34, h * 0.28, l * 0.08, w * 0.08, h * 0.50),
        _box(-l * 0.33, -w * 0.34, h * 0.28, l * 0.08, w * 0.08, h * 0.50),
        _box(l * 0.33, -w * 0.34, h * 0.28, l * 0.08, w * 0.08, h * 0.50),
        _box(0, w * 0.34, h * 0.74, l * 0.78, w * 0.10, h * 0.46, roll=-6.0),
    ]
    angle = math.radians(facing)
    cosine, sine = math.cos(angle), math.sin(angle)
    transformed: list[FurniturePart] = []
    for part in parts:
        x, y, z = part.centre
        transformed.append(
            BoxPart(
                (
                    centre_x + x * cosine - y * sine,
                    centre_y + x * sine + y * cosine,
                    z,
                ),
                part.size,
                part.yaw_degrees + facing,
                part.pitch_degrees,
                part.roll_degrees,
            )
        )
    return transformed


def furniture_parts(
    furniture_type: str,
    length: float,
    width: float,
    height: float,
) -> list[FurniturePart]:
    """Return a reusable, detailed local furniture assembly."""
    l, w, h = length, width, height
    if furniture_type == "bed":
        parts: list[FurniturePart] = [
            _box(0, 0, h * 0.12, l, w, h * 0.24),
            _box(0, 0, h * 0.35, l * 0.94, w * 0.94, h * 0.28),
            _box(-l * 0.46, 0, h * 0.58, l * 0.08, w, h * 0.84),
            _box(l * 0.12, 0, h * 0.52, l * 0.55, w * 0.92, h * 0.08),
            _box(-l * 0.28, -w * 0.23, h * 0.55, l * 0.25, w * 0.30, h * 0.10, pitch=8),
            _box(-l * 0.28, w * 0.23, h * 0.55, l * 0.25, w * 0.30, h * 0.10, pitch=8),
        ]
        for x in (-l * 0.43, l * 0.43):
            for y in (-w * 0.42, w * 0.42):
                parts.append(_box(x, y, h * 0.04, l * 0.06, w * 0.06, h * 0.08))
        return parts
    if furniture_type in {"sofa", "armchair"}:
        cushion_count = 3 if furniture_type == "sofa" and l > 1.4 else 1
        parts = [
            _box(0, 0, h * 0.18, l, w * 0.80, h * 0.30),
            _box(0, w * 0.39, h * 0.62, l * 0.90, w * 0.16, h * 0.68, roll=-5),
            _box(-l * 0.45, 0, h * 0.48, l * 0.10, w * 0.82, h * 0.48),
            _box(l * 0.45, 0, h * 0.48, l * 0.10, w * 0.82, h * 0.48),
        ]
        usable = l * 0.78
        for index in range(cushion_count):
            x = -usable / 2 + usable * (index + 0.5) / cushion_count
            parts.extend(
                [
                    _box(x, -w * 0.06, h * 0.40, usable / cushion_count * 0.94, w * 0.62, h * 0.16),
                    _box(x, w * 0.27, h * 0.66, usable / cushion_count * 0.92, w * 0.13, h * 0.44, roll=-8),
                ]
            )
        for x in (-l * 0.40, l * 0.40):
            for y in (-w * 0.27, w * 0.27):
                parts.append(_box(x, y, h * 0.045, l * 0.045, w * 0.045, h * 0.09))
        return parts
    if furniture_type == "dining_table":
        parts = [_box(0, 0, h * 0.93, l * 0.62, w * 0.52, h * 0.14)]
        for x in (-l * 0.25, l * 0.25):
            for y in (-w * 0.19, w * 0.19):
                parts.append(_box(x, y, h * 0.46, l * 0.055, w * 0.055, h * 0.84))
        chair_l, chair_w, chair_h = l * 0.18, w * 0.22, h * 0.92
        for x, y, facing in (
            (-l * 0.39, -w * 0.34, 90.0),
            (-l * 0.39, w * 0.34, 90.0),
            (l * 0.39, -w * 0.34, -90.0),
            (l * 0.39, w * 0.34, -90.0),
        ):
            parts.extend(_chair_parts(chair_l, chair_w, chair_h, centre_x=x, centre_y=y, facing=facing))
        return parts
    if furniture_type in {"chair", "dining_chair"}:
        return _chair_parts(l, w, h)
    if furniture_type == "office_chair":
        parts = [
            _box(0, -w * 0.04, h * 0.48, l * 0.72, w * 0.65, h * 0.10),
            _box(0, w * 0.30, h * 0.74, l * 0.72, w * 0.10, h * 0.48, roll=-8),
            _cylinder(0, 0, h * 0.28, l * 0.12, l * 0.12, h * 0.38, segments=12),
        ]
        for angle in range(0, 360, 72):
            radians = math.radians(angle)
            parts.append(_box(math.cos(radians) * l * 0.25, math.sin(radians) * w * 0.25, h * 0.07, l * 0.36, w * 0.05, h * 0.05, yaw=angle))
            parts.append(_cylinder(math.cos(radians) * l * 0.40, math.sin(radians) * w * 0.40, h * 0.04, l * 0.08, w * 0.08, h * 0.08, segments=10))
        return parts
    if furniture_type == "bar_stool":
        parts = [_cylinder(0, 0, h * 0.78, l * 0.78, w * 0.78, h * 0.12)]
        for x in (-l * 0.28, l * 0.28):
            for y in (-w * 0.28, w * 0.28):
                parts.append(_box(x, y, h * 0.38, l * 0.07, w * 0.07, h * 0.72))
        parts.extend([
            _box(0, -w * 0.31, h * 0.36, l * 0.62, w * 0.04, h * 0.04),
            _box(0, w * 0.31, h * 0.36, l * 0.62, w * 0.04, h * 0.04),
        ])
        return parts
    if furniture_type in {"coffee_table", "desk", "bedside_table", "bench"}:
        top_z = h * (0.92 if furniture_type != "bench" else 0.82)
        top_height = h * (0.16 if furniture_type != "bench" else 0.28)
        parts = [_box(0, 0, top_z, l, w, top_height)]
        for x in (-l * 0.42, l * 0.42):
            for y in (-w * 0.36, w * 0.36):
                parts.append(_box(x, y, h * 0.42, l * 0.07, w * 0.07, h * 0.76))
        if furniture_type in {"desk", "bedside_table"}:
            parts.extend([
                _box(0, -w * 0.42, h * 0.68, l * 0.82, w * 0.05, h * 0.28),
                _box(0, -w * 0.46, h * 0.68, l * 0.16, w * 0.04, h * 0.035),
            ])
        return parts
    if furniture_type == "round_table":
        return [
            _cylinder(0, 0, h * 0.93, l, w, h * 0.14, segments=24),
            _cylinder(0, 0, h * 0.48, l * 0.12, w * 0.12, h * 0.82, segments=16),
            _cylinder(0, 0, h * 0.08, l * 0.48, w * 0.48, h * 0.12, segments=20),
        ]
    if furniture_type in {"cabinet", "sideboard", "tv_console", "wardrobe"}:
        body_height = h * (0.92 if furniture_type == "wardrobe" else 0.78)
        body_z = h * (0.48 if furniture_type == "wardrobe" else 0.52)
        parts = [
            _box(0, 0, body_z, l, w, body_height),
            _box(0, 0, h * 0.97, l * 1.02, w * 1.04, h * 0.06),
        ]
        door_count = max(2, min(4, round(l / max(w, 0.35))))
        panel_length = l * 0.92 / door_count
        for index in range(door_count):
            x = -l * 0.46 + panel_length * (index + 0.5)
            parts.extend([
                _box(x, -w * 0.505, body_z, panel_length * 0.94, w * 0.035, body_height * 0.88),
                _box(x + panel_length * 0.28, -w * 0.535, body_z, l * 0.018, w * 0.025, h * 0.14),
            ])
        for x in (-l * 0.42, l * 0.42):
            parts.append(_box(x, 0, h * 0.06, l * 0.07, w * 0.72, h * 0.12))
        return parts
    if furniture_type == "bookshelf":
        parts = [
            _box(-l * 0.46, 0, h * 0.5, l * 0.08, w, h),
            _box(l * 0.46, 0, h * 0.5, l * 0.08, w, h),
            _box(0, w * 0.44, h * 0.5, l * 0.84, w * 0.08, h),
        ]
        for z in (h * 0.04, h * 0.28, h * 0.52, h * 0.76, h * 0.97):
            parts.append(_box(0, 0, z, l * 0.92, w, h * 0.06))
        return parts
    if furniture_type == "toilet":
        return [
            _cylinder(l * 0.12, 0, h * 0.22, l * 0.58, w * 0.72, h * 0.42, segments=18),
            _cylinder(l * 0.12, 0, h * 0.47, l * 0.72, w, h * 0.16, segments=20),
            _box(-l * 0.35, 0, h * 0.62, l * 0.26, w * 0.9, h * 0.68),
            _box(l * 0.12, 0, h * 0.60, l * 0.65, w * 0.92, h * 0.06),
        ]
    if furniture_type == "basin":
        return [
            _cylinder(0, 0, h * 0.39, l * 0.30, w * 0.30, h * 0.72, segments=16),
            _box(0, 0, h * 0.80, l, w, h * 0.18),
            _cylinder(0, -w * 0.02, h * 0.91, l * 0.58, w * 0.62, h * 0.10, segments=20),
            _cylinder(-l * 0.28, w * 0.18, h * 0.90, l * 0.06, w * 0.06, h * 0.16, segments=10),
        ]
    if furniture_type == "bathtub":
        rail = min(l, w) * 0.10
        return [
            _box(0, 0, h * 0.08, l, w, h * 0.16),
            _box(0, -w * 0.45, h * 0.5, l, rail, h),
            _box(0, w * 0.45, h * 0.5, l, rail, h),
            _box(-l * 0.45, 0, h * 0.5, rail, w, h),
            _box(l * 0.45, 0, h * 0.5, rail, w, h),
            _box(-l * 0.34, 0, h * 0.20, l * 0.18, w * 0.72, h * 0.10, pitch=-12),
        ]
    if furniture_type == "shower":
        return [
            _box(0, 0, h * 0.025, l, w, h * 0.05),
            _box(-l * 0.48, 0, h * 0.50, l * 0.04, w, h),
            _box(0, w * 0.48, h * 0.50, l, w * 0.04, h),
            _cylinder(-l * 0.32, w * 0.38, h * 0.62, l * 0.035, w * 0.035, h * 0.68, segments=10),
            _cylinder(-l * 0.32, w * 0.25, h * 0.92, l * 0.22, w * 0.22, h * 0.06, segments=14),
        ]
    if furniture_type in {"kitchen_counter", "sink"}:
        parts = [
            _box(0, 0, h * 0.43, l, w * 0.94, h * 0.78),
            _box(0, 0, h * 0.92, l * 1.02, w, h * 0.12),
        ]
        panel_count = max(1, min(5, round(l / 0.55)))
        panel_length = l * 0.94 / panel_count
        for index in range(panel_count):
            x = -l * 0.47 + panel_length * (index + 0.5)
            parts.extend([
                _box(x, -w * 0.49, h * 0.43, panel_length * 0.92, w * 0.035, h * 0.64),
                _box(x, -w * 0.52, h * 0.55, panel_length * 0.28, w * 0.025, h * 0.035),
            ])
        parts.extend([
            _cylinder(0, 0, h * 0.94, l * 0.38, w * 0.52, h * 0.08, segments=18),
            _cylinder(-l * 0.18, w * 0.24, h * 0.86, l * 0.04, w * 0.04, h * 0.22, segments=10),
        ])
        return parts
    if furniture_type in {"appliance", "refrigerator", "oven"}:
        door_split = 0.56 if furniture_type == "refrigerator" else 0.72
        return [
            _box(0, 0, h * 0.50, l, w, h),
            _box(0, -w * 0.505, h * door_split, l * 0.92, w * 0.035, h * 0.48),
            _box(l * 0.34, -w * 0.535, h * door_split, l * 0.035, w * 0.025, h * 0.30),
            _box(0, -w * 0.53, h * 0.18, l * 0.62, w * 0.025, h * 0.05),
        ]
    if furniture_type == "floor_lamp":
        return [
            _cylinder(0, 0, h * 0.035, l * 0.72, w * 0.72, h * 0.07, segments=20),
            _cylinder(0, 0, h * 0.48, l * 0.08, w * 0.08, h * 0.90, segments=12),
            _cylinder(0, 0, h * 0.88, l, w, h * 0.24, segments=20),
        ]
    if furniture_type == "outdoor_lounger":
        return [
            _box(l * 0.18, 0, h * 0.20, l * 0.62, w, h * 0.16),
            _box(-l * 0.27, 0, h * 0.50, l * 0.50, w, h * 0.16, pitch=-38),
            _box(l * 0.46, 0, h * 0.10, l * 0.08, w, h * 0.20),
            _box(-l * 0.46, 0, h * 0.12, l * 0.08, w, h * 0.24),
            _box(l * 0.12, 0, h * 0.33, l * 0.52, w * 0.92, h * 0.08),
        ]
    return [_box(0, 0, h / 2, l, w, h)]


def _rotate_xyz(
    point: tuple[float, float, float],
    *,
    yaw: float = 0.0,
    pitch: float = 0.0,
    roll: float = 0.0,
) -> tuple[float, float, float]:
    x, y, z = point
    roll_r = math.radians(roll)
    y, z = y * math.cos(roll_r) - z * math.sin(roll_r), y * math.sin(roll_r) + z * math.cos(roll_r)
    pitch_r = math.radians(pitch)
    x, z = x * math.cos(pitch_r) + z * math.sin(pitch_r), -x * math.sin(pitch_r) + z * math.cos(pitch_r)
    yaw_r = math.radians(yaw)
    return (
        x * math.cos(yaw_r) - y * math.sin(yaw_r),
        x * math.sin(yaw_r) + y * math.cos(yaw_r),
        z,
    )


def _append_box(
    part: BoxPart,
    vertices: list[tuple[float, float, float]],
    faces: list[list[int]],
) -> None:
    centre_x, centre_y, centre_z = part.centre
    length, width, height = part.size
    offset = len(vertices)
    for dx, dy, dz in (
        (-length / 2, -width / 2, -height / 2),
        (length / 2, -width / 2, -height / 2),
        (length / 2, width / 2, -height / 2),
        (-length / 2, width / 2, -height / 2),
        (-length / 2, -width / 2, height / 2),
        (length / 2, -width / 2, height / 2),
        (length / 2, width / 2, height / 2),
        (-length / 2, width / 2, height / 2),
    ):
        x, y, z = _rotate_xyz(
            (dx, dy, dz),
            yaw=part.yaw_degrees,
            pitch=part.pitch_degrees,
            roll=part.roll_degrees,
        )
        vertices.append((centre_x + x, centre_y + y, centre_z + z))
    faces.extend(
        [[offset + index for index in face] for face in (
            [3, 2, 1, 0], [4, 5, 6, 7], [0, 1, 5, 4],
            [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7],
        )]
    )


def _append_cylinder(
    part: CylinderPart,
    vertices: list[tuple[float, float, float]],
    faces: list[list[int]],
) -> None:
    centre_x, centre_y, centre_z = part.centre
    length, width, height = part.size
    segments = max(8, part.segments)
    offset = len(vertices)
    for z in (-height / 2, height / 2):
        for index in range(segments):
            angle = math.tau * index / segments
            x, y, local_z = _rotate_xyz(
                (math.cos(angle) * length / 2, math.sin(angle) * width / 2, z),
                yaw=part.yaw_degrees,
            )
            vertices.append((centre_x + x, centre_y + y, centre_z + local_z))
    bottom_centre = len(vertices)
    vertices.append((centre_x, centre_y, centre_z - height / 2))
    top_centre = len(vertices)
    vertices.append((centre_x, centre_y, centre_z + height / 2))
    for index in range(segments):
        following = (index + 1) % segments
        bottom = offset + index
        bottom_next = offset + following
        top = offset + segments + index
        top_next = offset + segments + following
        faces.extend(
            [
                [bottom, bottom_next, top_next, top],
                [bottom_centre, bottom_next, bottom],
                [top_centre, top, top_next],
            ]
        )


def build_furniture_mesh(
    furniture_type: str,
    length: float,
    width: float,
    height: float,
    *,
    centre: tuple[float, float] = (0.0, 0.0),
    base_z: float = 0.0,
    rotation_degrees: float = 0.0,
) -> tuple[list[tuple[float, float, float]], list[list[int]]]:
    """Build a detailed furniture mesh shared by every generation workflow."""
    local_vertices: list[tuple[float, float, float]] = []
    faces: list[list[int]] = []
    for part in furniture_parts(furniture_type, length, width, height):
        if isinstance(part, BoxPart):
            _append_box(part, local_vertices, faces)
        else:
            _append_cylinder(part, local_vertices, faces)
    angle = math.radians(rotation_degrees)
    cosine, sine = math.cos(angle), math.sin(angle)
    vertices = [
        (
            centre[0] + x * cosine - y * sine,
            centre[1] + x * sine + y * cosine,
            base_z + z,
        )
        for x, y, z in local_vertices
    ]
    return vertices, faces
