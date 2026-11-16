from __future__ import annotations

from bim_multi.building_spec import BuildingLayoutSpec, compile_building_layout
from bim_multi.cad_import.service import _catalog_furniture_components
from bim_multi.furniture import (
    FURNITURE_CATALOG,
    FURNITURE_TYPES,
    build_furniture_mesh,
    get_furniture_definition,
)


def test_every_catalog_type_builds_bounded_mesh() -> None:
    assert set(FURNITURE_TYPES) == set(FURNITURE_CATALOG)
    for furniture_type in FURNITURE_TYPES:
        definition = get_furniture_definition(furniture_type)
        length, width, height = definition.default_size
        vertices, faces = build_furniture_mesh(
            furniture_type,
            length,
            width,
            height,
        )
        assert vertices
        assert faces
        assert min(vertex[2] for vertex in vertices) >= -1e-9
        assert max(vertex[2] for vertex in vertices) <= height + 1e-9
        if furniture_type != "other":
            assert len(vertices) >= 32
            assert len(faces) >= 24


def test_catalog_defaults_compile_without_explicit_dimensions() -> None:
    layout = BuildingLayoutSpec.model_validate(
        {
            "components": [
                {
                    "kind": "furniture",
                    "name": "Catalog Sofa",
                    "position": {"kind": "xy", "x": 2.0, "y": 2.0},
                    "furniture_type": "sofa",
                },
                {
                    "kind": "furniture",
                    "name": "Catalog Toilet",
                    "position": {"kind": "xy", "x": 5.0, "y": 2.0},
                    "furniture_type": "toilet",
                },
            ]
        }
    )
    sofa, toilet = layout.components
    assert (sofa.length, sofa.width, sofa.height) == (2.1, 0.9, 0.85)
    assert sofa.appearance is not None
    assert sofa.appearance.material == "Upholstery"
    assert toilet.ifc_class == "IfcSanitaryTerminal"
    assert toilet.predefined_type == "TOILETPAN"

    compiled = compile_building_layout(
        layout,
        default_length=8.0,
        default_width=6.0,
        default_storeys=1,
        default_storey_height=3.0,
        default_thickness=0.1,
    )
    elements = {element["name"]: element for element in compiled.elements}
    assert elements["Catalog Sofa"]["shape"] == "mesh"
    assert len(elements["Catalog Sofa"]["vertices"]) >= 100
    assert elements["Catalog Toilet"]["ifc_class"] == "IfcSanitaryTerminal"
    assert elements["Catalog Toilet"]["attributes"]["PredefinedType"] == "TOILETPAN"


def test_catalog_mesh_rotation_preserves_centre_and_base() -> None:
    vertices, _ = build_furniture_mesh(
        "bookshelf",
        1.0,
        0.35,
        1.8,
        centre=(4.0, 5.0),
        base_z=2.5,
        rotation_degrees=90.0,
    )
    assert min(vertex[2] for vertex in vertices) == 2.5
    assert max(vertex[2] for vertex in vertices) == 4.3
    assert min(vertex[0] for vertex in vertices) >= 4.0 - 0.35 / 2 - 1e-9
    assert max(vertex[0] for vertex in vertices) <= 4.0 + 0.35 / 2 + 1e-9


def test_legacy_cad_point_element_is_upgraded_to_catalog_furniture() -> None:
    analysis = {
        "recognized": {
            "furniture_candidates": [
                {
                    "name": "CAD Sofa 1",
                    "type": "sofa",
                    "position": [3.0, 4.0],
                    "length": 2.2,
                    "width": 0.9,
                    "height": 0.85,
                }
            ]
        }
    }
    components = _catalog_furniture_components(
        analysis,
        [
            {
                "kind": "point_element",
                "name": "CAD Sofa 1",
                "position": {"kind": "xy", "x": 3.0, "y": 4.0},
                "length": 2.2,
                "width": 0.9,
                "height": 0.85,
                "rotation_degrees": 90.0,
                "ifc_class": "IfcFurnishingElement",
            }
        ],
    )
    assert components[0]["kind"] == "furniture"
    assert components[0]["furniture_type"] == "sofa"
    assert components[0]["appearance"]["material"] == "Upholstery"
