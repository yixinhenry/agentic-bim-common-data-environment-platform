from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from bim_multi import agent, projects, storage
from bim_multi.building_spec import SpaceComponentSpec
from bim_multi.domain import Identity, ProjectRole, ROLE_PROFILES
from bim_multi.ifc_generation import IFCGenerationTools
from bim_multi.ifc_tools import ToolContext


def _context(
    tmp_path: Path,
    identity: Identity,
    role: ProjectRole,
) -> tuple[ToolContext, Path]:
    db_path = tmp_path / "app.db"
    storage.init_db(db_path)
    root = tmp_path / "project"
    root.mkdir(parents=True)
    project_id = storage.create_project(db_path, "Natural Language Project", root)
    conversation_id = storage.ensure_role_conversation(db_path, project_id, role)
    return (
        ToolContext(
            db_path=db_path,
            project_id=project_id,
            conversation_id=conversation_id,
            identity=identity,
            input_message="Create a simple discipline model from zero.",
            project_role=role,
            user_identity=identity,
            task_id="model-create-task",
            task_type="model_create",
        ),
        root,
    )


def test_new_project_starts_without_uploaded_models(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    storage.init_db(db_path)

    project_id = projects.create(db_path, tmp_path / "projects", "Empty project")

    assert storage.project_files(db_path, project_id) == {}
    assert storage.model_slots(db_path, project_id) == {}


def test_every_discipline_team_role_can_use_from_zero_tool(tmp_path: Path) -> None:
    for role, profile in ROLE_PROFILES.items():
        if profile.identity not in {Identity.ARC, Identity.STR, Identity.MEP}:
            continue
        context, _ = _context(tmp_path / role.value, profile.identity, role)
        assert context.can_create_ifc
        assert "create_ifc_from_zero" in agent.available_tool_names(context)


@pytest.mark.parametrize(
    ("identity", "role", "template", "expected_products", "expected_types"),
    [
        (
            Identity.ARC,
            ProjectRole.ARC_CHK,
            "rectangular_shell",
            5,
            {"IfcSlab": 1, "IfcWall": 4},
        ),
        (
            Identity.STR,
            ProjectRole.STR_LEAD,
            "structural_frame",
            9,
            {"IfcColumn": 4, "IfcBeam": 4, "IfcSlab": 1},
        ),
        (
            Identity.MEP,
            ProjectRole.MEP_MOD_HVAC,
            "linear_services",
            2,
            {"IfcDuctSegment": 1, "IfcPipeSegment": 1},
        ),
    ],
)
def test_discipline_templates_create_verified_wip_ifc(
    tmp_path: Path,
    identity: Identity,
    role: ProjectRole,
    template: str,
    expected_products: int,
    expected_types: dict[str, int],
) -> None:
    import ifcopenshell

    context, root = _context(tmp_path, identity, role)
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            f"{identity.value}.ifc",
            "Generated model",
            template=template,
            length=10,
            width=8,
            storeys=1,
            storey_height=3,
            thickness=0.2,
        )
    )

    target = root / "models" / "WIP" / f"{identity.value}.ifc"
    model = ifcopenshell.open(str(target))
    assert result["created_products"] == expected_products
    assert result["verification"]["represented_product_count"] == expected_products
    assert result["verification"]["schema"] == "IFC4"
    assert len(result["verification"]["element_bounds"]) == expected_products
    if template == "rectangular_shell":
        assert result["verification"]["overall_bounds"] == {
            "min": [0.0, 0.0, 0.0],
            "max": [10.0, 8.0, 3.0],
            "dimensions": [10.0, 8.0, 3.0],
        }
    assert target.is_file()
    assert {name: len(model.by_type(name)) for name in expected_types} == expected_types
    slot = storage.get_model_slot(
        context.db_path, context.project_id, identity.value, "WIP"
    )
    assert slot is not None
    assert slot["generation"] == 1
    assert slot["created_by_role"] == role.value
    assert storage.project_files(context.db_path, context.project_id)[identity.value][
        "path"
    ] == str(target.resolve())
    event = storage.list_audit_events(
        context.db_path, context.project_id, context.conversation_id
    )[0]
    assert event["operation"] == "create_ifc_from_zero"
    assert event["status"] == "completed"


def test_custom_elements_support_box_and_segment_geometry(tmp_path: Path) -> None:
    import ifcopenshell
    import ifcopenshell.geom

    context, root = _context(tmp_path, Identity.STR, ProjectRole.STR_MOD_STEEL)
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "STR.ifc",
            "Custom frame",
            template="empty",
            elements=[
                {
                    "ifc_class": "IfcColumn",
                    "name": "Column A",
                    "storey": 0,
                    "shape": "box",
                    "position": [1, 2, 0],
                    "length": 0.4,
                    "width": 0.4,
                    "height": 3,
                },
                {
                    "ifc_class": "IfcBeam",
                    "name": "Diagonal Beam",
                    "storey": 0,
                    "shape": "segment",
                    "start": [1, 2, 3],
                    "end": [5, 6, 3],
                    "cross_section_width": 0.3,
                    "cross_section_height": 0.5,
                },
            ],
        )
    )

    model = ifcopenshell.open(str(root / "models" / "WIP" / "STR.ifc"))
    settings = ifcopenshell.geom.settings()
    assert result["created_products"] == 2
    assert all(
        ifcopenshell.geom.create_shape(settings, product).geometry.verts
        for product in [*model.by_type("IfcColumn"), *model.by_type("IfcBeam")]
    )


def test_box_position_is_interpreted_as_its_centre(tmp_path: Path) -> None:
    context, _ = _context(tmp_path, Identity.ARC, ProjectRole.ARC_MOD_SHELL)
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Centred wall",
            elements=[
                {
                    "ifc_class": "IfcWall",
                    "name": "South Wall",
                    "shape": "box",
                    "position": [6, 0.1, 1.6],
                    "length": 12,
                    "width": 0.2,
                    "height": 3.2,
                }
            ],
        )
    )

    assert result["verification"]["overall_bounds"] == {
        "min": [0.0, 0.0, 0.0],
        "max": [12.0, 0.2, 3.2],
        "dimensions": [12.0, 0.2, 3.2],
    }


def test_semantic_layout_derives_corner_columns_inside_building_frame(
    tmp_path: Path,
) -> None:
    import ifcopenshell
    import ifcopenshell.geom

    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Equipment room",
            length=12,
            width=8,
            storey_height=3.2,
            thickness=0.2,
            layout={
                "components": [
                    {
                        "kind": "shell",
                        "name": "Equipment Room",
                        "boundary": "main",
                        "wall_height": 3.2,
                    },
                    {
                        "kind": "column_set",
                        "name": "Corner Column",
                        "placement": "boundary_vertices",
                        "boundary": "main",
                        "section_width": 0.4,
                        "section_depth": 0.4,
                    },
                ]
            },
        )
    )

    model = ifcopenshell.open(str(root / "models" / "WIP" / "ARC.ifc"))
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    columns = model.by_type("IfcColumn")
    assert len(columns) == 4
    for column in columns:
        shape = ifcopenshell.geom.create_shape(settings, column)
        vertices = shape.geometry.verts
        minimum = [min(vertices[axis::3]) for axis in range(3)]
        maximum = [max(vertices[axis::3]) for axis in range(3)]
        assert -1e-6 <= minimum[0] <= maximum[0] <= 12 + 1e-6
        assert -1e-6 <= minimum[1] <= maximum[1] <= 8 + 1e-6
        assert [round(maximum[i] - minimum[i], 6) for i in range(3)] == [0.4, 0.4, 3.2]
        container = column.ContainedInStructure[0].RelatingStructure
        assert column.ObjectPlacement.PlacementRelTo == container.ObjectPlacement

    assert result["generation_mode"] == "semantic_layout"
    assert result["verification"]["overall_bounds"] == {
        "min": [0.0, 0.0, 0.0],
        "max": [12.0, 8.0, 3.2],
        "dimensions": [12.0, 8.0, 3.2],
    }
    assert result["verification"]["placement_contract"] == "passed"
    assert result["verification"]["semantic_relationships"] == {
        "status": "passed",
        "check_count": 1,
    }


def test_semantic_layout_resolves_grid_intersections_without_element_xyz(
    tmp_path: Path,
) -> None:
    context, _ = _context(tmp_path, Identity.STR, ProjectRole.STR_LEAD)
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "STR.ifc",
            "Grid frame",
            layout={
                "grid": {
                    "x_axes": [
                        {"name": "A", "coordinate": 1.0},
                        {"name": "B", "coordinate": 9.0},
                    ],
                    "y_axes": [
                        {"name": "1", "coordinate": 1.5},
                        {"name": "2", "coordinate": 6.5},
                    ],
                },
                "components": [
                    {
                        "kind": "column_set",
                        "name": "Grid Column",
                        "placement": "grid_intersections",
                        "grid_intersections": [
                            {"x_axis": "A", "y_axis": "1"},
                            {"x_axis": "B", "y_axis": "2"},
                        ],
                        "section_width": 0.3,
                        "section_depth": 0.3,
                    }
                ],
            },
        )
    )

    bounds = sorted(
        result["verification"]["element_bounds"], key=lambda item: item["name"]
    )
    centres = [
        [
            round((item["min"][axis] + item["max"][axis]) / 2, 6)
            for axis in range(2)
        ]
        for item in bounds
    ]
    assert centres == [[1.0, 1.5], [9.0, 6.5]]
    assert result["verification"]["semantic_relationships"]["check_count"] == 1


def test_semantic_layout_creates_common_building_components_and_relationships(
    tmp_path: Path,
) -> None:
    import ifcopenshell
    import ifcopenshell.geom

    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Complete semantic house",
            length=10,
            width=8,
            storeys=2,
            storey_height=3,
            layout={
                "levels": [
                    {"name": "L1", "elevation": 0, "height": 3},
                    {"name": "L2", "elevation": 3, "height": 3},
                    {"name": "Roof", "elevation": 6, "height": 1},
                ],
                "boundaries": [
                    {
                        "kind": "rectangle",
                        "name": "living",
                        "origin": [0.3, 0.3],
                        "length": 4.4,
                        "width": 7.4,
                    },
                    {
                        "kind": "rectangle",
                        "name": "footing",
                        "origin": [1, 1],
                        "length": 2,
                        "width": 2,
                    },
                ],
                "components": [
                    {"kind": "shell", "name": "GF Shell", "level": "L1"},
                    {
                        "kind": "door",
                        "name": "Entrance Door",
                        "level": "L1",
                        "host": "GF Shell",
                        "host_side": "south",
                        "distance_from_start": 2,
                    },
                    {
                        "kind": "window",
                        "name": "Living Window",
                        "level": "L1",
                        "host": "GF Shell",
                        "host_side": "west",
                        "distance_from_start": 3,
                    },
                    {
                        "kind": "opening",
                        "name": "Kitchen Pass Through",
                        "level": "L1",
                        "host": "GF Shell",
                        "host_side": "east",
                        "distance_from_start": 2,
                        "width": 1,
                        "height": 1.2,
                        "sill_height": 1,
                    },
                    {
                        "kind": "stair",
                        "name": "Main Stair",
                        "level": "L1",
                        "top_level": "L2",
                        "start": {"kind": "xy", "x": 5, "y": 0.5},
                        "end": {"kind": "xy", "x": 5, "y": 3.5},
                        "width": 0.9,
                        "risers": 16,
                        "landing_length": 0.5,
                    },
                    {
                        "kind": "ramp",
                        "name": "Entry Ramp",
                        "level": "L1",
                        "rise": 0.3,
                        "start": {"kind": "xy", "x": 6, "y": 1},
                        "end": {"kind": "xy", "x": 8, "y": 1},
                    },
                    {
                        "kind": "railing",
                        "name": "Landing Guard",
                        "level": "L2",
                        "points": [
                            {"kind": "xy", "x": 5, "y": 3.5},
                            {"kind": "xy", "x": 6.5, "y": 3.5},
                        ],
                    },
                    {
                        "kind": "roof",
                        "name": "Main Roof",
                        "level": "Roof",
                    },
                    {
                        "kind": "space",
                        "name": "Living Room",
                        "boundary": "living",
                        "level": "L1",
                    },
                    {
                        "kind": "curtain_wall",
                        "name": "Glazed Screen",
                        "level": "L1",
                        "points": [
                            {"kind": "xy", "x": 6, "y": 6},
                            {"kind": "xy", "x": 8, "y": 6},
                        ],
                        "height": 2.4,
                    },
                    {
                        "kind": "area",
                        "name": "Pad Footing",
                        "boundary": "footing",
                        "level": "L1",
                        "base_offset": -0.4,
                        "thickness": 0.4,
                        "ifc_class": "IfcFooting",
                        "predefined_type": "PAD_FOOTING",
                    },
                    {
                        "kind": "point_element",
                        "name": "Kitchen Cabinet",
                        "level": "L1",
                        "position": {"kind": "xy", "x": 8, "y": 2},
                        "length": 1.2,
                        "width": 0.6,
                        "height": 0.9,
                        "ifc_class": "IfcFurnishingElement",
                    },
                ],
            },
        )
    )

    model = ifcopenshell.open(str(root / "models" / "WIP" / "ARC.ifc"))
    assert len(model.by_type("IfcDoor")) == 1
    assert len(model.by_type("IfcWindow")) == 1
    assert len(model.by_type("IfcOpeningElement")) == 3
    assert len(model.by_type("IfcRelVoidsElement")) == 3
    assert len(model.by_type("IfcRelFillsElement")) == 2
    assert len(model.by_type("IfcStair")) == 1
    assert len(model.by_type("IfcStairFlight")) == 1
    assert len(model.by_type("IfcRamp")) == 1
    assert len(model.by_type("IfcRampFlight")) == 1
    assert len(model.by_type("IfcRailing")) == 1
    assert len(model.by_type("IfcRoof")) == 1
    assert len(model.by_type("IfcSpace")) == 1
    assert len(model.by_type("IfcCurtainWall")) == 1
    assert len(model.by_type("IfcFooting")) == 1
    assert len(model.by_type("IfcFurnishingElement")) == 1
    assert result["verification"]["placement_contract"] == "passed"
    assert result["verification"]["appearance_contract"] == "passed"
    assert result["verification"]["relationship_contract"]["status"] == "passed"
    assert result["verification"]["relationship_contract"]["check_count"] == 8

    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    stair = model.by_type("IfcStairFlight")[0]
    vertices = ifcopenshell.geom.create_shape(settings, stair).geometry.verts
    assert round(min(vertices[2::3]), 6) == 0.0
    assert round(max(vertices[2::3]), 6) == 3.0
    door = model.by_type("IfcDoor")[0]
    window = model.by_type("IfcWindow")[0]
    assert door.ObjectPlacement is not None
    assert window.ObjectPlacement is not None
    assert model.by_type("IfcSurfaceStyleRendering")
    assert model.by_type("IfcRelAssociatesMaterial")


def test_furniture_components_generate_detailed_compound_meshes(tmp_path: Path) -> None:
    import ifcopenshell
    import ifcopenshell.geom

    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_MOD_INTERIOR)
    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc",
        "Detailed furniture",
        layout={
            "components": [
                {
                    "kind": "furniture",
                    "name": "Double Bed",
                    "position": {"kind": "xy", "x": 3, "y": 3},
                    "length": 2.1,
                    "width": 1.6,
                    "height": 0.9,
                    "rotation_degrees": 90,
                    "furniture_type": "bed",
                },
                {
                    "kind": "furniture",
                    "name": "Dining Set",
                    "position": {"kind": "xy", "x": 7, "y": 3},
                    "length": 2.2,
                    "width": 1.4,
                    "height": 0.75,
                    "furniture_type": "dining_table",
                },
                {
                    "kind": "furniture",
                    "name": "Toilet",
                    "position": {"kind": "xy", "x": 2, "y": 7},
                    "length": 0.7,
                    "width": 0.45,
                    "height": 0.8,
                    "furniture_type": "toilet",
                    "ifc_class": "IfcSanitaryTerminal",
                    "predefined_type": "TOILETPAN",
                },
            ]
        },
    )

    model = ifcopenshell.open(str(root / "models" / "WIP" / "ARC.ifc"))
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    bed = next(item for item in model.by_type("IfcFurnishingElement") if item.Name == "Double Bed")
    dining = next(item for item in model.by_type("IfcFurnishingElement") if item.Name == "Dining Set")
    toilet = model.by_type("IfcSanitaryTerminal")[0]
    assert len(ifcopenshell.geom.create_shape(settings, bed).geometry.verts) > 24
    assert len(ifcopenshell.geom.create_shape(settings, dining).geometry.verts) > 100
    assert len(ifcopenshell.geom.create_shape(settings, toilet).geometry.verts) > 24
    assert toilet.PredefinedType == "TOILETPAN"


def test_hosted_component_rejects_unknown_or_non_wall_host(tmp_path: Path) -> None:
    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)
    with pytest.raises(ValueError, match="unknown host"):
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Invalid hosted element",
            layout={
                "components": [
                    {
                        "kind": "door",
                        "name": "Door",
                        "host": "Missing Wall",
                        "distance_from_start": 1,
                    }
                ]
            },
        )
    assert not (root / "models" / "WIP" / "ARC.ifc").exists()


def test_shell_component_name_is_a_valid_default_host_alias(tmp_path: Path) -> None:
    import ifcopenshell

    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)
    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc",
        "Host alias",
        layout={
            "components": [
                {"kind": "shell", "name": "Ground Floor Shell"},
                {
                    "kind": "door",
                    "name": "Main Entrance Door",
                    "host": "Ground Floor Shell",
                    "distance_from_start": 2,
                },
            ]
        },
    )

    model = ifcopenshell.open(str(root / "models" / "WIP" / "ARC.ifc"))
    opening = model.by_type("IfcOpeningElement")[0]
    assert opening.VoidsElements[0].RelatingBuildingElement.Name == "Ground Floor Shell Wall 1"


def test_boundary_walls_and_hosted_openings_stay_inside_footprint(
    tmp_path: Path,
) -> None:
    import ifcopenshell

    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)

    def point(x: float, y: float) -> dict[str, object]:
        return {"kind": "xy", "x": x, "y": y}

    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Boundary-aligned house",
            length=10,
            width=8,
            thickness=0.24,
            layout={
                "components": [
                    {
                        "kind": "wall_path",
                        "name": "South Wall",
                        "points": [point(0, 0), point(10, 0)],
                        "thickness": 0.24,
                    },
                    {
                        "kind": "wall_path",
                        "name": "North Wall",
                        "points": [point(0, 8), point(10, 8)],
                        "thickness": 0.24,
                    },
                    {
                        "kind": "wall_path",
                        "name": "West Wall",
                        "points": [point(0, 0), point(0, 8)],
                        "thickness": 0.24,
                    },
                    {
                        "kind": "wall_path",
                        "name": "East Wall",
                        "points": [point(10, 0), point(10, 8)],
                        "thickness": 0.24,
                    },
                    {
                        "kind": "door",
                        "name": "Entrance",
                        "host": "South Wall",
                        "distance_from_start": 2,
                    },
                    {
                        "kind": "window",
                        "name": "North Window",
                        "host": "North Wall",
                        "distance_from_start": 2,
                    },
                    {
                        "kind": "window",
                        "name": "East Window",
                        "host": "East Wall",
                        "distance_from_start": 2,
                    },
                    {
                        "kind": "window",
                        "name": "West Window",
                        "host": "West Wall",
                        "distance_from_start": 2,
                    },
                ]
            },
        )
    )

    assert result["verification"]["overall_bounds"]["min"][:2] == [0.0, 0.0]
    assert result["verification"]["overall_bounds"]["max"][:2] == [10.0, 8.0]
    assert result["verification"]["validation_issue_count"] == 0
    for bounds in result["verification"]["element_bounds"]:
        assert 0.0 <= bounds["min"][0] <= bounds["max"][0] <= 10.0
        assert 0.0 <= bounds["min"][1] <= bounds["max"][1] <= 8.0

    model = ifcopenshell.open(str(root / "models" / "WIP" / "ARC.ifc"))
    styles = model.by_type("IfcSurfaceStyleRendering")
    assert styles
    assert {style.ReflectanceMethod for style in styles} == {"NOTDEFINED"}


def test_spaces_are_trimmed_to_adjacent_wall_inner_faces(tmp_path: Path) -> None:
    context, _ = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)

    def point(x: float, y: float) -> dict[str, object]:
        return {"kind": "xy", "x": x, "y": y}

    room_boundaries = [
        {"kind": "rectangle", "name": "living", "origin": [0, 0], "length": 6, "width": 8},
        {"kind": "rectangle", "name": "kitchen", "origin": [6, 4], "length": 4, "width": 4},
        {"kind": "rectangle", "name": "dining", "origin": [8, 0], "length": 2, "width": 4},
        {"kind": "rectangle", "name": "bathroom", "origin": [6, 0], "length": 2, "width": 2.5},
    ]
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Interior space volumes",
            length=10,
            width=8,
            thickness=0.2,
            layout={
                "boundaries": room_boundaries,
                "components": [
                    {
                        "kind": "shell",
                        "name": "Perimeter Shell",
                        "wall_thickness": 0.2,
                        "include_slab": False,
                    },
                    {
                        "kind": "wall_path",
                        "name": "Partition X6",
                        "points": [point(6, 0), point(6, 8)],
                        "thickness": 0.1,
                    },
                    {
                        "kind": "wall_path",
                        "name": "Partition Y4",
                        "points": [point(6, 4), point(10, 4)],
                        "thickness": 0.1,
                    },
                    {
                        "kind": "wall_path",
                        "name": "Partition X8",
                        "points": [point(8, 0), point(8, 2.5)],
                        "thickness": 0.1,
                    },
                    {
                        "kind": "wall_path",
                        "name": "Partition Y2.5",
                        "points": [point(6, 2.5), point(8, 2.5)],
                        "thickness": 0.1,
                    },
                    *[
                        {
                            "kind": "space",
                            "name": name.title(),
                            "boundary": name,
                        }
                        for name in ("living", "kitchen", "dining", "bathroom")
                    ],
                ],
            },
        )
    )

    bounds = {
        item["name"]: (item["min"][:2], item["max"][:2])
        for item in result["verification"]["element_bounds"]
        if item["ifc_type"] == "IfcSpace"
    }
    assert bounds == {
        "Living": ([0.2, 0.2], [5.95, 7.8]),
        "Kitchen": ([6.05, 4.05], [9.8, 7.8]),
        "Dining": ([8.05, 0.2], [9.8, 3.95]),
        "Bathroom": ([6.05, 0.2], [7.95, 2.45]),
    }
    assert result["verification"]["validation_issue_count"] == 0


def test_common_room_usage_is_normalized_to_ifc4_space_type(tmp_path: Path) -> None:
    import ifcopenshell

    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Living room type",
            layout={
                "components": [
                    {"kind": "shell", "name": "Shell"},
                    {
                        "kind": "space",
                        "name": "Living Room",
                        "boundary": "main",
                        "predefined_type": "LIVING",
                    },
                ]
            },
        )
    )

    model = ifcopenshell.open(str(root / "models" / "WIP" / "ARC.ifc"))
    assert model.by_type("IfcSpace")[0].PredefinedType == "INTERNAL"
    assert result["verification"]["validation_issue_count"] == 0
    assert SpaceComponentSpec.model_json_schema()["properties"]["predefined_type"][
        "enum"
    ] == [
        "SPACE",
        "PARKING",
        "GFA",
        "INTERNAL",
        "EXTERNAL",
        "USERDEFINED",
        "NOTDEFINED",
    ]


@pytest.mark.parametrize(
    ("roof_type", "expected_panels", "expected_gables", "expected_enum"),
    [
        ("flat", 0, 0, "FLAT_ROOF"),
        ("shed", 1, 0, "SHED_ROOF"),
        ("gable", 2, 2, "GABLE_ROOF"),
        ("hip", 4, 0, "HIP_ROOF"),
    ],
)
def test_roof_component_supports_basic_roof_forms(
    tmp_path: Path,
    roof_type: str,
    expected_panels: int,
    expected_gables: int,
    expected_enum: str,
) -> None:
    import ifcopenshell
    import ifcopenshell.geom

    context, root = _context(
        tmp_path / roof_type, Identity.ARC, ProjectRole.ARC_MOD_SHELL
    )
    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            f"{roof_type} roof",
            length=10,
            width=8,
            layout={
                "levels": [{"name": "Roof", "elevation": 3, "height": 2}],
                "components": [
                    {
                        "kind": "roof",
                        "name": "Main Roof",
                        "level": "Roof",
                        "roof_type": roof_type,
                        "ridge_direction": "long",
                        "slope_direction": "y+",
                        "rise": 1.8,
                        "thickness": 0.15,
                    }
                ],
            },
        )
    )

    model = ifcopenshell.open(
        str(root / "models" / "WIP" / "ARC.ifc")
    )
    roof = model.by_type("IfcRoof")[0]
    assert roof.PredefinedType == expected_enum
    panels = [
        slab for slab in model.by_type("IfcSlab") if slab.PredefinedType == "ROOF"
    ]
    assert len(panels) == expected_panels
    assert len(
        [wall for wall in model.by_type("IfcWall") if "Gable Wall" in wall.Name]
    ) == expected_gables
    assert result["verification"]["appearance_contract"] == "passed"

    if roof_type == "flat":
        assert roof.Representation is not None
        return
    assert roof.Representation is None
    assert len(roof.IsDecomposedBy) == 1
    assert len(roof.IsDecomposedBy[0].RelatedObjects) == expected_panels
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    for panel in panels:
        vertices = ifcopenshell.geom.create_shape(settings, panel).geometry.verts
        assert round(max(vertices[2::3]), 6) == 4.8
        assert max(vertices[2::3]) > min(vertices[2::3])


def test_gable_enclosure_uses_wall_boundary_inside_roof_overhang(
    tmp_path: Path,
) -> None:
    import ifcopenshell
    import ifcopenshell.geom

    context, root = _context(
        tmp_path, Identity.ARC, ProjectRole.ARC_MOD_SHELL
    )
    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc",
        "Enclosed overhanging gable roof",
        layout={
            "levels": [{"name": "L1", "elevation": 0, "height": 3}],
            "boundaries": [
                {
                    "kind": "rectangle",
                    "name": "walls",
                    "origin": [0, 0],
                    "length": 10,
                    "width": 8,
                },
                {
                    "kind": "rectangle",
                    "name": "roof",
                    "origin": [-1, -1],
                    "length": 12,
                    "width": 10,
                },
            ],
            "components": [
                {
                    "kind": "roof",
                    "name": "Main Roof",
                    "boundary": "roof",
                    "gable_wall_boundary": "walls",
                    "level": "L1",
                    "base_offset": 3,
                    "roof_type": "gable",
                    "ridge_direction": "long",
                    "rise": 2,
                    "thickness": 0.2,
                }
            ],
        },
    )

    model = ifcopenshell.open(str(root / "models" / "WIP" / "ARC.ifc"))
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    gables = [wall for wall in model.by_type("IfcWall") if "Gable Wall" in wall.Name]
    assert len(gables) == 2
    x_bounds = []
    for wall in gables:
        vertices = ifcopenshell.geom.create_shape(settings, wall).geometry.verts
        x_bounds.append((min(vertices[0::3]), max(vertices[0::3])))
        assert min(vertices[2::3]) == pytest.approx(3.0)
        assert max(vertices[2::3]) == pytest.approx(4.8)
    assert min(value for pair in x_bounds for value in pair) == pytest.approx(0.0)
    assert max(value for pair in x_bounds for value in pair) == pytest.approx(10.0)
    eave_infills = [
        wall for wall in model.by_type("IfcWall") if "Eave Infill Wall" in wall.Name
    ]
    assert len(eave_infills) == 2
    for wall in eave_infills:
        vertices = ifcopenshell.geom.create_shape(settings, wall).geometry.verts
        assert min(vertices[2::3]) == pytest.approx(3.0)
        assert max(vertices[2::3]) > 3.0


def test_tool_schema_rejects_incomplete_box_before_generation(tmp_path: Path) -> None:
    from langchain_core.tools import StructuredTool

    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_MOD_SHELL)
    tool = StructuredTool.from_function(
        name="create_ifc_from_zero",
        description="test",
        func=IFCGenerationTools(context).create_ifc_from_zero,
        handle_validation_error=lambda error: f"correct and retry: {error}",
    )

    result = tool.invoke(
        {
            "file_name": "ARC.ifc",
            "model_name": "Invalid model",
            "elements": [
                {
                    "ifc_class": "IfcWall",
                    "shape": "box",
                    "position": [6, 0.1, 1.6],
                    "width": 0.2,
                    "height": 3.2,
                }
            ],
        }
    )

    assert "correct and retry" in result
    assert "length" in result
    assert not (root / "models" / "WIP" / "ARC.ifc").exists()


def test_agent_generation_tool_exposes_derived_cad_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import langchain.agents
    import langchain_openai
    from langchain_core.messages import AIMessage

    context, _ = _context(tmp_path, Identity.ARC, ProjectRole.ARC_MOD_SHELL)

    class FakeAgent:
        def invoke(self, payload, config=None):
            return {"messages": [AIMessage(content="ok")]}

    def capture_create_agent(*, model, tools, system_prompt):
        generation_tool = next(
            tool for tool in tools if tool.name == "create_ifc_from_zero"
        )
        assert "allow_inferred_cad_geometry" in generation_tool.args_schema.model_fields
        return FakeAgent()

    monkeypatch.setattr(agent, "availability_message", lambda: None)
    monkeypatch.setattr(langchain.agents, "create_agent", capture_create_agent)
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", lambda **kwargs: object())

    assert agent.run_agent(
        Identity.ARC,
        context,
        [{"role": "user", "content": "Create the approved derived CAD layout."}],
    ) == "ok"


@pytest.mark.parametrize(
    ("identity", "role", "ifc_class"),
    [
        (Identity.ARC, ProjectRole.ARC_MOD_SHELL, "IfcDuctSegment"),
        (Identity.STR, ProjectRole.STR_CHK, "IfcLightFixture"),
        (Identity.MEP, ProjectRole.MEP_LEAD, "IfcWall"),
    ],
)
def test_component_classes_are_not_hardcoded_by_team(
    tmp_path: Path,
    identity: Identity,
    role: ProjectRole,
    ifc_class: str,
) -> None:
    import ifcopenshell

    context, root = _context(tmp_path, identity, role)
    IFCGenerationTools(context).create_ifc_from_zero(
        f"{identity.value}.ifc",
        "Flexible elements",
        elements=[
            {
                "ifc_class": ifc_class,
                "name": "Unrestricted element",
                "shape": "box",
                "position": [0, 0, 0],
                "length": 1,
                "width": 1,
                "height": 1,
            }
        ],
    )

    model = ifcopenshell.open(
        str(root / "models" / "WIP" / f"{identity.value}.ifc")
    )
    assert len(model.by_type(ifc_class)) == 1


def test_from_zero_creation_is_idempotent_within_one_task_and_never_overwrites(
    tmp_path: Path,
) -> None:
    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_LEAD)
    tool = IFCGenerationTools(context)
    tool.create_ifc_from_zero("ARC.ifc", "First", template="rectangular_shell")
    target = root / "models" / "WIP" / "ARC.ifc"
    original = target.read_bytes()

    repeated = json.loads(
        tool.create_ifc_from_zero(
            "ARC.ifc", "Second", template="rectangular_shell"
        )
    )
    assert repeated["status"] == "already_created_by_task"
    assert target.read_bytes() == original

    other_task = replace(context, task_id="other-model-create-task")
    with pytest.raises(FileExistsError, match="never overwrites"):
        IFCGenerationTools(other_task).create_ifc_from_zero(
            "ARC.ifc", "Other task", template="rectangular_shell"
        )

    assert target.read_bytes() == original
    slot = storage.get_model_slot(context.db_path, context.project_id, "ARC", "WIP")
    assert slot is not None and slot["generation"] == 1


def test_arc_modeler_can_atomically_replace_wip_from_cad(tmp_path: Path) -> None:
    context, root = _context(tmp_path, Identity.ARC, ProjectRole.ARC_MOD_SHELL)
    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc", "Initial", template="rectangular_shell"
    )
    target = root / "models" / "WIP" / "ARC.ifc"
    original = target.read_bytes()

    cad_context = replace(
        context,
        task_id="cad-auto-reference-1",
        cad_reference_context="CAD_REFERENCE_SENTINEL",
    )
    result = json.loads(
        IFCGenerationTools(cad_context).create_ifc_from_zero(
            "ARC.ifc",
            "Automatic CAD replacement",
            template="rectangular_shell",
            length=12.0,
            replace_existing=True,
        )
    )

    assert result["replaced_existing"] is True
    assert result["generation"] == 2
    assert result["source"] == "cad_reference_generation"
    assert target.read_bytes() != original
    assert not list(target.parent.glob(".ARC.ifc.*.backup"))
    assert not list(target.parent.glob(".ARC.ifc.*.generating"))


def test_cross_discipline_and_project_management_creation_are_denied(
    tmp_path: Path,
) -> None:
    context, _ = _context(tmp_path, Identity.ARC, ProjectRole.ARC_MOD_SHELL)
    with pytest.raises(PermissionError, match="not allowed to create MEP.ifc"):
        IFCGenerationTools(context).create_ifc_from_zero("MEP.ifc", "Denied")

    manager = ToolContext(
        db_path=context.db_path,
        project_id=context.project_id,
        conversation_id=context.conversation_id,
        identity=Identity.STR,
        input_message="Create STR.",
        project_role=ProjectRole.PM_MGR,
        user_identity=Identity.PROJECT_MANAGER,
        task_id="manager-create",
    )
    assert not manager.can_create_ifc
    with pytest.raises(PermissionError, match="not allowed to create STR.ifc"):
        IFCGenerationTools(manager).create_ifc_from_zero("STR.ifc", "Denied")


def test_client_cannot_delegate_model_creation(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    storage.init_db(db_path)
    root = tmp_path / "project"
    root.mkdir()
    project_id = storage.create_project(db_path, "Project", root)
    conversation_id = storage.ensure_conversation(
        db_path, project_id, Identity.PROJECT_MANAGER
    )
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.PROJECT_MANAGER,
        input_message="Create ARC.ifc from zero.",
        user_identity=Identity.CLIENT,
    )

    with pytest.raises(PermissionError, match="read-only IFC tasks"):
        agent._run_delegated_task(
            context,
            "ARC",
            "Create architecture",
            "Create ARC.ifc from zero.",
            task_type="model_create",
            target_files=["ARC.ifc"],
        )


def test_empty_project_delegation_can_create_first_wip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "app.db"
    storage.init_db(db_path)
    root = tmp_path / "project"
    root.mkdir()
    project_id = storage.create_project(db_path, "Project", root)
    conversation_id = storage.ensure_role_conversation(
        db_path, project_id, ProjectRole.ARC_LEAD
    )
    manager = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.PROJECT_MANAGER,
        input_message="Create a 10 by 8 metre architecture model from zero.",
        project_role=ProjectRole.ARC_LEAD,
        user_identity=Identity.ARC,
    )

    def create_model(identity, task_context, messages, system_prompt=None):
        assert identity is Identity.ARC
        assert task_context.task_type == "model_create"
        assert task_context.can_create_ifc
        assert agent.available_tool_names(task_context) == ("create_ifc_from_zero",)
        return IFCGenerationTools(task_context).create_ifc_from_zero(
            "ARC.ifc", "Delegated model"
        )

    monkeypatch.setattr(agent, "run_agent", create_model)
    response = json.loads(
        agent._run_delegated_task(
            manager,
            "ARC",
            "Create architecture",
            "Create the requested architecture model from zero.",
            task_type="model_create",
            target_files=["ARC.ifc"],
        )
    )

    assert response["status"] == "completed"
    assert (root / "models" / "WIP" / "ARC.ifc").is_file()
    task = storage.get_task(db_path, response["task_id"])
    assert task["task_type"] == "model_create"
    assert task["status"] == "completed"


def test_write_task_without_persisted_write_is_marked_partial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "app.db"
    storage.init_db(db_path)
    root = tmp_path / "project"
    root.mkdir()
    project_id = storage.create_project(db_path, "Project", root)
    conversation_id = storage.ensure_role_conversation(
        db_path, project_id, ProjectRole.ARC_LEAD
    )
    manager = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.PROJECT_MANAGER,
        input_message="Create ARC.ifc from zero.",
        project_role=ProjectRole.ARC_LEAD,
        user_identity=Identity.ARC,
    )

    monkeypatch.setattr(
        agent,
        "run_agent",
        lambda *args, **kwargs: "I analysed the request and prepared a plan.",
    )
    response = json.loads(
        agent._run_delegated_task(
            manager,
            "ARC",
            "Create architecture",
            "Create ARC.ifc from zero.",
            task_type="model_create",
            target_files=["ARC.ifc"],
        )
    )

    task = storage.get_task(db_path, response["task_id"])
    assert response["status"] == "partial"
    assert task["status"] == "partial"
    assert "No successful create_ifc_from_zero write" in task["error_text"]
    assert not (root / "models" / "WIP" / "ARC.ifc").exists()


def test_existing_wip_creation_delegation_returns_nonfatal_status(
    tmp_path: Path,
) -> None:
    specialist, root = _context(
        tmp_path, Identity.ARC, ProjectRole.ARC_LEAD
    )
    IFCGenerationTools(specialist).create_ifc_from_zero(
        "ARC.ifc", "Existing model"
    )
    manager = ToolContext(
        db_path=specialist.db_path,
        project_id=specialist.project_id,
        conversation_id=specialist.conversation_id,
        identity=Identity.PROJECT_MANAGER,
        input_message="Create ARC.ifc from zero.",
        project_role=ProjectRole.ARC_LEAD,
        user_identity=Identity.ARC,
    )

    response = json.loads(
        agent._run_delegated_task(
            manager,
            "ARC",
            "Create architecture",
            "Create ARC.ifc from zero.",
            task_type="model_create",
            target_files=["ARC.ifc"],
        )
    )

    assert response["status"] == "already_exists"
    assert "will not overwrite" in response["message"]
    assert (root / "models" / "WIP" / "ARC.ifc").is_file()
    assert storage.list_tasks(manager.db_path, manager.project_id) == []
