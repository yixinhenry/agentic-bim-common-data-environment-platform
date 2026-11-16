from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

import ezdxf
import ifcopenshell
import pytest

from bim_multi import agent, projects, storage
from bim_multi.cad_import import (
    auto_generate_arc_wip,
    cad_reference_context,
    reprocess_cad_reference,
    save_cad_reference,
)
from bim_multi.cad_import.analysis import analyze_dxf
from bim_multi.building_spec import BuildingLayoutSpec
from bim_multi.domain import Identity, ProjectRole
from bim_multi.ifc_generation import IFCGenerationTools
from bim_multi.ifc_tools import ToolContext


ARC_ROLES = (
    ProjectRole.ARC_MOD_SHELL,
    ProjectRole.ARC_MOD_INTERIOR,
    ProjectRole.ARC_MOD_FACADE,
    ProjectRole.ARC_MOD_FIRE,
    ProjectRole.ARC_MOD_SITE,
    ProjectRole.ARC_CHK,
    ProjectRole.ARC_LEAD,
)


def _project(tmp_path: Path, role: ProjectRole) -> tuple[Path, int, int]:
    db_path = tmp_path / "platform.db"
    storage.init_db(db_path)
    project_id = projects.create(db_path, tmp_path / "projects", "CAD Test")
    conversation_id = storage.ensure_role_conversation(db_path, project_id, role)
    return db_path, project_id, conversation_id


def _floor_plan_dxf(tmp_path: Path) -> bytes:
    path = tmp_path / "reference.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    document.layers.add("A-WALL")
    document.layers.add("A-OUTLINE")
    document.layers.add("A-DOOR")
    modelspace = document.modelspace()
    modelspace.add_line((0, 0), (5000, 0), dxfattribs={"layer": "A-WALL"})
    modelspace.add_line((0, 200), (5000, 200), dxfattribs={"layer": "A-WALL"})
    modelspace.add_line((0, 0), (0, 4000), dxfattribs={"layer": "A-WALL"})
    modelspace.add_line((200, 0), (200, 4000), dxfattribs={"layer": "A-WALL"})
    modelspace.add_lwpolyline(
        [(0, 0), (5000, 0), (5000, 4000), (0, 4000)],
        close=True,
        dxfattribs={"layer": "A-OUTLINE"},
    )
    door = document.blocks.new("D-01")
    door.add_line((0, 0), (900, 0))
    modelspace.add_blockref("D-01", (1000, 0), dxfattribs={"layer": "A-DOOR"})
    document.saveas(path)
    return path.read_bytes()


def _multi_view_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "multi-view.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    plan = document.blocks.new("cottage pl")
    plan.add_line((0, 0), (5000, 0))
    plan.add_line((0, 200), (5000, 200))
    elevation = document.blocks.new("cottage fr")
    elevation.add_line((0, 0), (10000, 0))
    elevation.add_line((0, 300), (10000, 300))
    modelspace = document.modelspace()
    modelspace.add_blockref("cottage pl", (0, 0))
    modelspace.add_blockref("cottage fr", (20000, 0))
    document.saveas(path)
    return path


def _ambiguous_parallel_lines_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "parallel-lines.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    document.layers.add("A-WALL")
    modelspace = document.modelspace()
    for y in (0, 100, 200):
        modelspace.add_line((0, y), (5000, y), dxfattribs={"layer": "A-WALL"})
    document.saveas(path)
    return path


def _small_closed_shape_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "small-shape.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    modelspace = document.modelspace()
    modelspace.add_line((0, 0), (10000, 0))
    modelspace.add_line((0, 100), (10000, 100))
    modelspace.add_line((0, 0), (0, 10000))
    modelspace.add_lwpolyline(
        [(100, 100), (600, 100), (600, 600), (100, 600)],
        close=True,
    )
    document.saveas(path)
    return path


def _fragmented_rectangle_dxf(
    tmp_path: Path,
    *,
    include_top: bool = True,
    include_window: bool = False,
) -> Path:
    path = tmp_path / "fragmented-rectangle.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    document.layers.add("A-WALL")
    modelspace = document.modelspace()

    horizontal_runs = [
        (0, 1500, 0),
        (2500, 5000, 0),
    ]
    if include_top:
        horizontal_runs.extend(
            [
                (0, 2000, 4000),
                (3000, 5000, 4000),
            ]
        )
    for start, end, y in horizontal_runs:
        inward = 100 if y == 0 else -100
        modelspace.add_line(
            (start, y),
            (end, y),
            dxfattribs={"layer": "A-WALL"},
        )
        modelspace.add_line(
            (start, y + inward),
            (end, y + inward),
            dxfattribs={"layer": "A-WALL"},
        )

    for x in (0, 5000):
        inward = 100 if x == 0 else -100
        for start, end in ((0, 1500), (2500, 4000)):
            modelspace.add_line(
                (x, start),
                (x, end),
                dxfattribs={"layer": "A-WALL"},
            )
            modelspace.add_line(
                (x + inward, start),
                (x + inward, end),
                dxfattribs={"layer": "A-WALL"},
            )
    if include_window:
        modelspace.add_line((1500, 50), (2500, 50))
        modelspace.add_line((1500, 0), (1500, 100))
        modelspace.add_line((2500, 0), (2500, 100))
    document.saveas(path)
    return path


def _door_arc_plan_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "door-arc-plan.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    document.layers.add("A-WALL")
    modelspace = document.modelspace()
    for start, end in ((0, 2000), (3000, 5000)):
        modelspace.add_line(
            (start, 2000),
            (end, 2000),
            dxfattribs={"layer": "A-WALL"},
        )
        modelspace.add_line(
            (start, 2100),
            (end, 2100),
            dxfattribs={"layer": "A-WALL"},
        )
    modelspace.add_arc(
        center=(2200, 2050),
        radius=800,
        start_angle=0,
        end_angle=90,
    )
    document.saveas(path)
    return path


def _gable_elevation_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "gable-elevations.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    plan = document.blocks.new("cottage pl")
    plan.add_line((0, 0), (5000, 0))
    plan.add_line((0, 100), (5000, 100))
    plan.add_lwpolyline(
        [(0, 0), (5000, 0), (5000, 4000), (0, 4000)],
        close=True,
        dxfattribs={"layer": "A-OUTLINE"},
    )
    for name in ("cottage fr", "cottage bk"):
        elevation = document.blocks.new(name)
        elevation.add_line((0, 3000), (1000, 3500))
        elevation.add_line((1000, 3500), (2000, 4000))
        elevation.add_line((2000, 4000), (3000, 3500))
        elevation.add_line((3000, 3500), (4000, 3000))
    modelspace = document.modelspace()
    modelspace.add_blockref("cottage pl", (0, 0))
    modelspace.add_blockref("cottage fr", (10000, 0))
    modelspace.add_blockref("cottage bk", (20000, 0))
    document.saveas(path)
    return path


def _window_plan_and_elevation_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "window-plan-and-elevation.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    plan = document.blocks.new("cottage pl")
    for start, end, y in (
        (0, 1500, 0),
        (2501, 5000, 0),
        (0, 2000, 4000),
        (3000, 5000, 4000),
    ):
        inward = 100 if y == 0 else -100
        plan.add_line((start, y), (end, y))
        plan.add_line((start, y + inward), (end, y + inward))
    for x in (0, 5000):
        inward = 100 if x == 0 else -100
        for start, end in ((0, 1500), (2500, 4000)):
            plan.add_line((x, start), (x, end))
            plan.add_line((x + inward, start), (x + inward, end))
    plan.add_line((1500, 50), (2501, 50))
    plan.add_line((1500, 0), (1500, 100))
    plan.add_line((2501, 0), (2501, 100))

    front = document.blocks.new("cottage fr")
    front.add_line((0, 0), (0, 2100))
    front.add_line((5000, 0), (5000, 2100))
    front.add_line((1500, 900), (1500, 2100))
    front.add_line((2501, 900), (2501, 2100))
    front.add_line((1500, 900), (2501, 900))
    front.add_line((1500, 2100), (2501, 2100))

    modelspace = document.modelspace()
    modelspace.add_blockref("cottage pl", (0, 0))
    modelspace.add_blockref("cottage fr", (10000, 0))
    document.saveas(path)
    return path


def _two_window_elevation_with_false_plan_gap_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "two-window-elevation.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    plan = document.blocks.new("cottage pl")
    for start, end, y in (
        (0, 1500, 0),
        (3500, 5000, 0),
        (0, 5000, 4000),
    ):
        inward = 100 if y == 0 else -100
        plan.add_line((start, y), (end, y))
        plan.add_line((start, y + inward), (end, y + inward))
    for x in (0, 5000):
        inward = 100 if x == 0 else -100
        plan.add_line((x, 0), (x, 4000))
        plan.add_line((x + inward, 0), (x + inward, 4000))
    # These frame runs make the central wall gap look like one plan window.
    plan.add_line((1500, 50), (3500, 50))
    plan.add_line((1500, 0), (1500, 100))
    plan.add_line((3500, 0), (3500, 100))

    front = document.blocks.new("cottage fr")
    front.add_line((0, 0), (0, 2100))
    front.add_line((5000, 0), (5000, 2100))
    for start, end in ((500, 1200), (3800, 4600)):
        front.add_line((start, 900), (start, 2100))
        front.add_line((end, 900), (end, 2100))
        front.add_line((start, 900), (end, 900))
        front.add_line((start, 2100), (end, 2100))

    modelspace = document.modelspace()
    modelspace.add_blockref("cottage pl", (0, 0))
    modelspace.add_blockref("cottage fr", (10000, 0))
    document.saveas(path)
    return path


@pytest.mark.parametrize("role", ARC_ROLES)
def test_every_arc_role_can_attach_and_parse_dxf(
    tmp_path: Path,
    role: ProjectRole,
) -> None:
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dxf",
        BytesIO(_floor_plan_dxf(tmp_path)),
        uploaded_by=role,
    )

    assert record["status"] == "ready"
    assert record["converter"] == "native_dxf"
    assert record["analysis"]["units"] == "millimetres"
    walls = record["analysis"]["recognized"]["wall_candidates"]
    assert walls
    assert walls[0]["thickness"] == pytest.approx(0.2)
    assert record["analysis"]["derived_layout"]["components"]
    assert any(
        component["name"] == "CAD Exterior Shell"
        for component in record["analysis"]["derived_layout"]["components"]
    )
    assert storage.list_cad_references(
        db_path, project_id, conversation_id=conversation_id
    )[0]["id"] == record["id"]


def test_non_arc_role_cannot_attach_cad(tmp_path: Path) -> None:
    role = ProjectRole.STR_CHK
    db_path, project_id, conversation_id = _project(tmp_path, role)
    with pytest.raises(PermissionError, match="only to ARC"):
        save_cad_reference(
            db_path,
            project_id,
            conversation_id,
            "floor-plan.dxf",
            BytesIO(_floor_plan_dxf(tmp_path)),
            uploaded_by=role,
        )


def test_dwg_without_converter_is_saved_with_actionable_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    role = ProjectRole.ARC_CHK
    db_path, project_id, conversation_id = _project(tmp_path, role)
    monkeypatch.delenv("BIM_MULTI_DWG_TO_DXF_COMMAND", raising=False)
    monkeypatch.delenv("ODA_FILE_CONVERTER", raising=False)
    monkeypatch.setenv("PATH", "")

    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dwg",
        BytesIO(b"AC1032 test fixture"),
        uploaded_by=role,
    )

    assert record["status"] == "conversion_required"
    assert Path(record["source_path"]).read_bytes() == b"AC1032 test fixture"
    context = cad_reference_context(record)
    assert "parse_status: conversion_required" in context
    assert "Do not infer geometry" in context


def test_ready_context_contains_metre_layout(tmp_path: Path) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dxf",
        BytesIO(_floor_plan_dxf(tmp_path)),
        uploaded_by=role,
    )

    context = cad_reference_context(record)
    assert "All coordinates below are building-local metres" in context
    assert '"suggested_layout"' in context
    assert record["source_sha256"] in context
    context_payload = context.split("CAD_ANALYSIS_JSON:\n", 1)[1]
    assert json.loads(context_payload)["recognized"]["wall_candidate_count"] >= 1


def test_explicit_plan_block_excludes_elevation_views(tmp_path: Path) -> None:
    analysis = analyze_dxf(_multi_view_dxf(tmp_path))

    assert analysis["selected_plan_views"] == ["cottage pl"]
    assert analysis["bounds_metres"]["max"] == [5.0, 0.2]
    assert len(analysis["recognized"]["wall_candidates"]) == 1
    assert analysis["recognized"]["block_references"][1]["category"] == "elevation_view"


def test_mutual_wall_pairing_does_not_emit_combinatorial_duplicates(
    tmp_path: Path,
) -> None:
    analysis = analyze_dxf(_ambiguous_parallel_lines_dxf(tmp_path))

    walls = analysis["recognized"]["wall_candidates"]
    assert len(walls) == 1
    assert walls[0]["evidence"] == "mutual_parallel_pair"
    assert walls[0]["confidence"] >= 0.8
    assert len(analysis["suggested_layout"]["components"]) == 1


def test_small_closed_feature_is_not_promoted_to_building_outline(
    tmp_path: Path,
) -> None:
    analysis = analyze_dxf(_small_closed_shape_dxf(tmp_path))

    assert analysis["recognized"]["closed_polygons"]
    assert analysis["recognized"]["building_outline"] is None
    assert analysis["suggested_layout"]["boundaries"] == []
    assert "building_outline" in analysis["generation_policy"]["review_required"]


def test_fragmented_perimeter_recovers_evidence_based_outline(
    tmp_path: Path,
) -> None:
    analysis = analyze_dxf(_fragmented_rectangle_dxf(tmp_path))

    outline = analysis["recognized"]["building_outline"]
    assert outline["evidence"] == "wall_network_envelope"
    assert outline["points"] == [
        [0.05, 0.05],
        [4.95, 0.05],
        [4.95, 3.95],
        [0.05, 3.95],
    ]
    assert min(outline["side_coverage"].values()) >= 0.45
    assert analysis["recognized"]["opening_candidates"]
    assert analysis["suggested_layout"]["boundaries"]
    assert "building_outline_confirmation" in analysis["generation_policy"][
        "review_required"
    ]
    assert analysis["recognized"]["room_candidates"]
    assert any(
        component["kind"] == "space"
        for component in analysis["derived_layout"]["components"]
    )


def test_wall_network_outline_requires_all_four_supported_sides(
    tmp_path: Path,
) -> None:
    analysis = analyze_dxf(
        _fragmented_rectangle_dxf(tmp_path, include_top=False)
    )

    assert analysis["recognized"]["building_outline"] is None
    assert analysis["recognized"]["opening_candidates"] == []
    assert analysis["suggested_layout"]["boundaries"] == []


def test_door_swing_arc_is_matched_to_wall_gap(tmp_path: Path) -> None:
    analysis = analyze_dxf(_door_arc_plan_dxf(tmp_path))

    doors = analysis["recognized"]["door_candidates"]
    assert len(doors) == 1
    assert doors[0]["classification"] == "door"
    assert doors[0]["wall_axis"] == "horizontal"
    assert doors[0]["width"] == pytest.approx(0.8)
    assert doors[0]["confidence"] >= 0.8
    assert doors[0]["generation_ready"] is True
    assert doors[0]["height"] == pytest.approx(2.1)
    assert doors[0]["height_source"] == "reviewable_standard_default"
    assert doors[0]["distance_from_host_start"] == pytest.approx(0.5)
    assert any(
        component["kind"] == "door"
        for component in analysis["derived_layout"]["components"]
    )


def test_approved_derived_door_creates_host_void_and_fill(tmp_path: Path) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    source = _door_arc_plan_dxf(tmp_path)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "door-arc-plan.dxf",
        BytesIO(source.read_bytes()),
        uploaded_by=role,
    )
    analysis = record["analysis"]
    layout_value = json.loads(json.dumps(analysis["suggested_layout"]))
    layout_value["boundaries"].extend(analysis["derived_layout"]["boundaries"])
    layout_value["components"].extend(analysis["derived_layout"]["components"])
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Include the evidence-based door and its host bridge.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-derived-door-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc",
        "CAD model with reviewed derived door",
        template="empty",
        length=analysis["generation_defaults"]["length"],
        width=analysis["generation_defaults"]["width"],
        thickness=0.02,
        layout=BuildingLayoutSpec.model_validate(layout_value),
        allow_inferred_cad_geometry=True,
    )

    model_path = Path(storage.get_model_slot(db_path, project_id, "ARC", "WIP")["path"])
    model = ifcopenshell.open(str(model_path))
    doors = model.by_type("IfcDoor")
    assert len(doors) == 1
    assert doors[0].OverallHeight == pytest.approx(2100.0)
    assert doors[0].OverallWidth == pytest.approx(800.0)
    assert len(model.by_type("IfcOpeningElement")) == 1
    assert len(model.by_type("IfcRelVoidsElement")) == 1
    assert len(model.by_type("IfcRelFillsElement")) == 1


def test_perimeter_frame_lines_classify_window_candidate(tmp_path: Path) -> None:
    analysis = analyze_dxf(
        _fragmented_rectangle_dxf(tmp_path, include_window=True)
    )

    windows = analysis["recognized"]["window_candidates"]
    assert windows
    assert windows[0]["classification"] == "window"
    assert windows[0]["side"] == "bottom"
    assert windows[0]["parallel_coverage"] >= 0.9
    assert windows[0]["jamb_line_count"] >= 2
    assert windows[0]["generation_ready"] is False
    assert analysis["confidence"]["window_detection"] >= 0.7


def test_named_elevation_makes_supported_window_generation_ready(
    tmp_path: Path,
) -> None:
    analysis = analyze_dxf(_window_plan_and_elevation_dxf(tmp_path))

    window = next(
        candidate
        for candidate in analysis["recognized"]["window_candidates"]
        if candidate["side"] == "bottom"
    )
    assert window["generation_ready"] is True
    assert window["sill_height"] == pytest.approx(0.9)
    assert window["height"] == pytest.approx(1.2)
    assert window["elevation_width_match"] == pytest.approx(1.001)
    assert window["elevation_width_error"] == pytest.approx(0.0)
    assert window["elevation_profile"]["view"] == "cottage fr"
    assert any(
        component["kind"] == "window"
        for component in analysis["derived_layout"]["components"]
    )
    assert any(
        component["kind"] == "wall_path"
        and component["name"] == "CAD Exterior Shell"
        and component["closed"] is True
        for component in analysis["derived_layout"]["components"]
    )
    assert any(
        component["kind"] == "slab"
        and component["name"] == "CAD Ground Slab"
        for component in analysis["derived_layout"]["components"]
    )
    window_component = next(
        component
        for component in analysis["derived_layout"]["components"]
        if component["kind"] == "window"
    )
    assert window_component["host"] == "CAD Exterior Shell"
    assert window_component["host_side"] == "south"


def test_named_elevation_replaces_false_plan_gap_with_each_window(
    tmp_path: Path,
) -> None:
    analysis = analyze_dxf(_two_window_elevation_with_false_plan_gap_dxf(tmp_path))

    windows = [
        candidate
        for candidate in analysis["recognized"]["window_candidates"]
        if candidate["side"] == "bottom"
    ]
    assert len(windows) == 2
    assert [window["width"] for window in windows] == pytest.approx([0.7, 0.8])
    centres = [
        (window["start"][0] + window["end"][0]) / 2.0
        for window in windows
    ]
    assert centres[0] < 1.2
    assert centres[1] > 3.7
    assert all(window["generation_ready"] for window in windows)
    assert all(
        window["evidence"]
        == "window_frame_position_mapped_from_named_elevation"
        for window in windows
    )


def test_approved_derived_window_creates_host_void_and_fill(tmp_path: Path) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    source = _window_plan_and_elevation_dxf(tmp_path)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "window-plan-and-elevation.dxf",
        BytesIO(source.read_bytes()),
        uploaded_by=role,
    )
    analysis = record["analysis"]
    layout_value = json.loads(json.dumps(analysis["suggested_layout"]))
    layout_value["boundaries"].extend(analysis["derived_layout"]["boundaries"])
    layout_value["components"].extend(analysis["derived_layout"]["components"])
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Include the evidence-based window and its host bridge.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-derived-window-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc",
        "CAD model with reviewed derived window",
        template="empty",
        length=analysis["generation_defaults"]["length"],
        width=analysis["generation_defaults"]["width"],
        layout=BuildingLayoutSpec.model_validate(layout_value),
        allow_inferred_cad_geometry=True,
    )

    model_path = Path(storage.get_model_slot(db_path, project_id, "ARC", "WIP")["path"])
    model = ifcopenshell.open(str(model_path))
    windows = model.by_type("IfcWindow")
    assert len(windows) == 1
    assert windows[0].OverallHeight == pytest.approx(1200.0)
    assert windows[0].OverallWidth == pytest.approx(1001.0)
    assert len(
        [wall for wall in model.by_type("IfcWall") if wall.Name.startswith("CAD Exterior Shell ")]
    ) == 4
    assert any(slab.Name == "CAD Ground Slab" for slab in model.by_type("IfcSlab"))
    assert len(model.by_type("IfcOpeningElement")) == 1
    assert len(model.by_type("IfcRelVoidsElement")) == 1
    assert len(model.by_type("IfcRelFillsElement")) == 1


def test_matching_elevations_produce_reviewable_gable_roof_candidate(
    tmp_path: Path,
) -> None:
    analysis = analyze_dxf(_gable_elevation_dxf(tmp_path))

    roof = analysis["recognized"]["roof_candidate"]
    assert roof["classification"] == "gable"
    assert roof["rise"] == pytest.approx(1.0)
    assert roof["confidence"] >= 0.8
    assert len(roof["elevation_profiles"]) == 2
    assert any(
        component["kind"] == "roof"
        for component in analysis["derived_layout"]["components"]
    )
    roof_component = next(
        component
        for component in analysis["derived_layout"]["components"]
        if component["kind"] == "roof"
    )
    assert roof_component["base_offset"] == pytest.approx(3.0)
    assert roof_component["include_gable_walls"] is True
    assert roof_component["gable_wall_boundary"] == "cad_outline"


def test_derived_gable_roof_is_generated_above_the_storey(tmp_path: Path) -> None:
    import ifcopenshell.geom

    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    source = _gable_elevation_dxf(tmp_path)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "gable-elevations.dxf",
        BytesIO(source.read_bytes()),
        uploaded_by=role,
    )
    analysis = record["analysis"]
    layout_value = json.loads(json.dumps(analysis["suggested_layout"]))
    roof_component = next(
        component
        for component in analysis["derived_layout"]["components"]
        if component["kind"] == "roof"
    )
    layout_value["components"].append(roof_component)
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Include the evidence-based main gable roof.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-derived-roof-height-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc",
        "CAD model with reviewed derived roof",
        template="empty",
        length=analysis["generation_defaults"]["length"],
        width=max(analysis["generation_defaults"]["width"], 0.2),
        layout=BuildingLayoutSpec.model_validate(layout_value),
        allow_inferred_cad_geometry=True,
    )

    model_path = Path(storage.get_model_slot(db_path, project_id, "ARC", "WIP")["path"])
    model = ifcopenshell.open(str(model_path))
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    roof_panels = [
        slab for slab in model.by_type("IfcSlab") if slab.PredefinedType == "ROOF"
    ]
    assert len(roof_panels) == 2
    assert len(
        [wall for wall in model.by_type("IfcWall") if "Gable Wall" in wall.Name]
    ) == 2
    maximum_z = max(
        max(ifcopenshell.geom.create_shape(settings, panel).geometry.verts[2::3])
        for panel in roof_panels
    )
    assert maximum_z == pytest.approx(4.0)


def test_saved_reference_can_be_reprocessed_without_reupload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    monkeypatch.delenv("BIM_MULTI_DWG_TO_DXF_COMMAND", raising=False)
    monkeypatch.setenv("PATH", "")
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dwg",
        BytesIO(b"AC1032 pending converter"),
        uploaded_by=role,
    )
    dxf_path = tmp_path / "converted.dxf"
    dxf_path.write_bytes(_floor_plan_dxf(tmp_path))
    monkeypatch.setattr(
        "bim_multi.cad_import.service.convert_to_dxf",
        lambda source, output_dir: (dxf_path, "test converter"),
    )

    updated = reprocess_cad_reference(
        db_path,
        project_id,
        record["id"],
        requested_by=role,
    )

    assert updated["status"] == "ready"
    assert updated["converter"] == "test converter"
    assert updated["source_sha256"] == record["source_sha256"]
    assert updated["analysis"]["recognized"]["wall_candidates"]


def test_cad_context_is_carried_into_arc_generation_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "platform.db"
    storage.init_db(db_path)
    root = tmp_path / "project"
    root.mkdir()
    project_id = storage.create_project(db_path, "CAD Delegation", root)
    conversation_id = storage.ensure_role_conversation(
        db_path, project_id, ProjectRole.ARC_LEAD
    )
    manager = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.PROJECT_MANAGER,
        input_message="Create ARC.ifc from the attached CAD.",
        project_role=ProjectRole.ARC_LEAD,
        user_identity=Identity.ARC,
        cad_reference_context="CAD_REFERENCE_SENTINEL",
    )

    def create_model(identity, task_context, messages, system_prompt=None):
        assert identity is Identity.ARC
        assert task_context.cad_reference_context == "CAD_REFERENCE_SENTINEL"
        assert "CAD_REFERENCE_SENTINEL" in messages[-1]["content"]
        return IFCGenerationTools(task_context).create_ifc_from_zero(
            "ARC.ifc", "CAD reference model"
        )

    monkeypatch.setattr(agent, "run_agent", create_model)
    response = json.loads(
        agent._run_delegated_task(
            manager,
            "ARC",
            "Create from CAD",
            "Create the requested architecture model.",
            task_type="model_create",
            target_files=["ARC.ifc"],
        )
    )

    result = json.loads(response["summary"])
    assert response["status"] == "completed"
    assert result["source"] == "cad_reference_generation"


def test_recognized_cad_layout_generates_wall_ifc(tmp_path: Path) -> None:
    role = ProjectRole.ARC_MOD_SHELL
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dxf",
        BytesIO(_floor_plan_dxf(tmp_path)),
        uploaded_by=role,
    )
    analysis = record["analysis"]
    defaults = analysis["generation_defaults"]
    layout_value = json.loads(json.dumps(analysis["suggested_layout"]))
    layout_value["boundaries"].extend(analysis["derived_layout"]["boundaries"])
    shell_components = [
        component
        for component in analysis["derived_layout"]["components"]
        if component["name"] in {"CAD Exterior Shell", "CAD Ground Slab"}
    ]
    layout_value["components"].extend(shell_components)
    layout_value["components"][0]["name"] = "User-labelled reference shell"
    layout_value["components"][0]["height"] = 3.4
    layout = BuildingLayoutSpec.model_validate(layout_value)
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Generate from CAD.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-generation-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    result = json.loads(
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Recognized CAD plan",
            template="empty",
            length=defaults["length"],
            width=defaults["width"],
            layout=layout,
            allow_inferred_cad_geometry=True,
        )
    )

    model_path = Path(storage.get_model_slot(db_path, project_id, "ARC", "WIP")["path"])
    model = ifcopenshell.open(str(model_path))
    assert model.by_type("IfcWall")
    assert result["generation_mode"] == "semantic_layout"
    assert result["source"] == "cad_reference_generation"


def test_completed_kimi_analysis_generates_arc_wip_without_agent_choice(
    tmp_path: Path,
) -> None:
    role = ProjectRole.ARC_MOD_SHELL
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dxf",
        BytesIO(_floor_plan_dxf(tmp_path)),
        uploaded_by=role,
    )
    record["analysis"]["vision"] = {
        "status": "completed",
        "model": "kimi-k3",
        "result": {"views": [{"view_type": "plan"}]},
    }

    result = auto_generate_arc_wip(
        db_path,
        project_id,
        conversation_id,
        record,
        requested_by=role,
        input_message="自动从 CAD 生成 IFC。",
    )

    model_path = Path(storage.get_model_slot(db_path, project_id, "ARC", "WIP")["path"])
    model = ifcopenshell.open(str(model_path))
    assert result["generation"] == 1
    assert result["replaced_existing"] is False
    assert result["source"] == "cad_reference_generation"
    assert model.by_type("IfcWall")
    assert model.by_type("IfcSlab")


def test_reference_only_generation_rejects_omitted_evidence(
    tmp_path: Path,
) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "door-arc-plan.dxf",
        BytesIO(_door_arc_plan_dxf(tmp_path).read_bytes()),
        uploaded_by=role,
    )
    layout_value = json.loads(json.dumps(record["analysis"]["suggested_layout"]))
    assert len(layout_value["components"]) >= 2
    layout_value["components"] = layout_value["components"][:-1]
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Generate every supported CAD wall.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-completeness-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    with pytest.raises(ValueError, match="suggested component"):
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Incomplete CAD reference model",
            template="empty",
            length=record["analysis"]["generation_defaults"]["length"],
            width=record["analysis"]["generation_defaults"]["width"],
            thickness=0.02,
            layout=BuildingLayoutSpec.model_validate(layout_value),
        )


def test_reference_only_generation_rejects_invented_components(
    tmp_path: Path,
) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "door-arc-plan.dxf",
        BytesIO(_door_arc_plan_dxf(tmp_path).read_bytes()),
        uploaded_by=role,
    )
    layout_value = json.loads(json.dumps(record["analysis"]["suggested_layout"]))
    layout_value["components"].append(
        {
            "kind": "roof",
            "name": "Invented Roof",
            "boundary": "cad_outline",
            "level": "L1",
        }
    )
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Generate only geometry supported by CAD evidence.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-strict-generation-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    with pytest.raises(ValueError, match="no approved CAD evidence"):
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Strict CAD reference model",
            template="empty",
            length=record["analysis"]["generation_defaults"]["length"],
            width=record["analysis"]["generation_defaults"]["width"],
            thickness=0.02,
            layout=BuildingLayoutSpec.model_validate(layout_value),
        )


def test_explicit_inference_accepts_only_application_derived_layout(
    tmp_path: Path,
) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dxf",
        BytesIO(_floor_plan_dxf(tmp_path)),
        uploaded_by=role,
    )
    analysis = record["analysis"]
    assert analysis["derived_layout"]["components"]
    layout_value = json.loads(json.dumps(analysis["suggested_layout"]))
    layout_value["boundaries"].extend(analysis["derived_layout"]["boundaries"])
    layout_value["components"].append(analysis["derived_layout"]["components"][0])
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Include the evidence-based derived room candidate.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-derived-layout-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    IFCGenerationTools(context).create_ifc_from_zero(
        "ARC.ifc",
        "CAD model with reviewed derived room",
        template="empty",
        length=analysis["generation_defaults"]["length"],
        width=analysis["generation_defaults"]["width"],
        layout=BuildingLayoutSpec.model_validate(layout_value),
        allow_inferred_cad_geometry=True,
    )

    model_path = Path(storage.get_model_slot(db_path, project_id, "ARC", "WIP")["path"])
    assert ifcopenshell.open(str(model_path)).by_type("IfcSpace")


def test_explicit_inference_still_rejects_arbitrary_geometry(
    tmp_path: Path,
) -> None:
    role = ProjectRole.ARC_LEAD
    db_path, project_id, conversation_id = _project(tmp_path, role)
    record = save_cad_reference(
        db_path,
        project_id,
        conversation_id,
        "floor-plan.dxf",
        BytesIO(_floor_plan_dxf(tmp_path)),
        uploaded_by=role,
    )
    analysis = record["analysis"]
    layout_value = json.loads(json.dumps(analysis["suggested_layout"]))
    layout_value["components"].append(
        {
            "kind": "roof",
            "name": "Unsupported invented roof",
            "boundary": "cad_outline",
            "level": "L1",
        }
    )
    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=conversation_id,
        identity=Identity.ARC,
        input_message="Use only evidence-based inferred geometry.",
        project_role=role,
        user_identity=Identity.ARC,
        task_id="cad-derived-guard-test",
        task_type="model_create",
        cad_reference_context=cad_reference_context(record),
    )

    with pytest.raises(ValueError, match="absent from both"):
        IFCGenerationTools(context).create_ifc_from_zero(
            "ARC.ifc",
            "Guarded derived CAD model",
            template="empty",
            length=analysis["generation_defaults"]["length"],
            width=analysis["generation_defaults"]["width"],
            layout=BuildingLayoutSpec.model_validate(layout_value),
            allow_inferred_cad_geometry=True,
        )
