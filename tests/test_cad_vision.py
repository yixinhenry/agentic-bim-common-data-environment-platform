from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import ezdxf
import httpx
import openai

from bim_multi.cad_import.analysis import analyze_dxf
from bim_multi.cad_import import vision


def _plan_only_dxf(tmp_path: Path, name: str = "drawing alpha") -> Path:
    path = tmp_path / "plan-only.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    plan = document.blocks.new(name)
    plan.add_lwpolyline(
        [(0, 0), (5000, 0), (5000, 4000), (0, 4000)],
        close=True,
    )
    plan.add_line((0, 100), (5000, 100))
    plan.add_line((100, 0), (100, 4000))
    document.modelspace().add_blockref(name, (0, 0))
    document.saveas(path)
    return path


def _generic_multi_view_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "generic-multi-view.dxf"
    document = ezdxf.new("R2018")
    document.units = ezdxf.units.MM
    plan = document.blocks.new("drawing alpha")
    plan.add_lwpolyline(
        [(0, 0), (5000, 0), (5000, 4000), (0, 4000)],
        close=True,
    )
    plan.add_line((0, 100), (5000, 100))
    plan.add_line((100, 0), (100, 4000))
    elevation = document.blocks.new("drawing beta")
    elevation.add_line((0, 0), (5000, 0))
    elevation.add_line((0, 0), (0, 2200))
    elevation.add_line((5000, 0), (5000, 2200))
    elevation.add_line((0, 2200), (2500, 3600))
    elevation.add_line((2500, 3600), (5000, 2200))
    modelspace = document.modelspace()
    modelspace.add_blockref("drawing alpha", (0, 0))
    modelspace.add_blockref("drawing beta", (10000, 0))
    document.saveas(path)
    return path


def _vision_result(rendered_views: list[vision.RenderedCadView]) -> dict:
    views = []
    for rendered in rendered_views:
        view_type = {
            "drawing alpha": "plan",
            "drawing beta": "front_elevation",
        }.get(rendered.source_name, "unknown")
        views.append(
            {
                "image_id": rendered.image_id,
                "view_type": view_type,
                "confidence": 0.98 if view_type != "unknown" else 0.4,
                "evidence": "Visible plan walls" if view_type == "plan" else "Visible geometry",
            }
        )
    return {
        "views": views,
        "drawing_assessment": {
            "geometry_support_level": "plan_with_elevations",
            "can_support_ifc_generation": True,
            "missing_information": [],
            "recommended_strategy": "Use the classified plan for XY geometry.",
        },
        "roof": {
            "type": "gable",
            "main_profile": "outermost visible profile",
            "front_porch_covered": "uncertain",
            "confidence": 0.8,
            "evidence": "Two outer slopes meet at one ridge.",
        },
        "opening_labels": [],
        "room_labels": [],
        "uncertainties": [],
    }


def test_plan_only_cad_is_rendered_without_requiring_elevations(
    tmp_path: Path,
    monkeypatch,
) -> None:
    path = _plan_only_dxf(tmp_path)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)
    monkeypatch.setattr(vision.config, "CAD_VISION_API_KEY", "")

    analysis = vision.enrich_analysis_with_cad_vision(
        path,
        analyze_dxf(path),
        tmp_path / "reference",
    )

    assert analysis["vision"]["status"] == "not_configured"
    assert analysis["vision"]["rendered_views"]
    assert (tmp_path / "reference" / "renders" / "cad_overview.png").is_file()
    assert analysis["recognized"]["roof_candidate"] is None


def test_kimi_streams_without_fixed_deadline_and_restarts_interrupted_phase(
    tmp_path: Path,
    monkeypatch,
) -> None:
    image = tmp_path / "plan.png"
    image.write_bytes(b"not-a-real-image")
    rendered = [
        vision.RenderedCadView(
            image_id="block-1",
            source_name="plan",
            source_kind="named_block",
            deterministic_hint="plan",
            entity_count=10,
            relative_area=1.0,
            path=image,
        )
    ]
    attempts = []
    client_options = {}

    class FakeCompletions:
        def create(self, **kwargs):
            attempts.append(kwargs)
            if len(attempts) == 1:
                raise vision._RetryableKimiResponseError("temporary interruption")
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(
                                {"furniture_labels": [], "uncertainties": []}
                            )
                        )
                    )
                ]
            )

    class FakeOpenAI:
        def __init__(self, **kwargs):
            client_options.update(kwargs)
            self.chat = SimpleNamespace(completions=FakeCompletions())

    events = []
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(vision.time, "sleep", lambda _: None)

    result = vision._request_kimi_analysis(
        rendered,
        {"selected_plan_views": ["plan"]},
        api_key="test-key",
        base_url="https://example.invalid/v1",
        model="kimi-k3",
        reasoning_effort="low",
        phase="furniture_grounding",
        timeout_seconds=0,
        retry_limit=2,
        event_callback=lambda event, message, payload: events.append(
            (event, message, payload)
        ),
    )

    assert result == {"furniture_labels": [], "uncertainties": []}
    assert len(attempts) == 2
    assert client_options["timeout"].read == 300.0
    assert attempts[-1]["stream"] is True
    assert events[0][0] == "kimi_request_restarting"
    assert events[0][2]["attempt"] == 2


def test_kimi_retry_policy_distinguishes_transient_and_actual_api_errors() -> None:
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    rate_response = httpx.Response(429, request=request)
    bad_response = httpx.Response(400, request=request)

    assert vision._is_retryable_kimi_error(
        openai.RateLimitError("slow down", response=rate_response, body=None)
    )
    assert not vision._is_retryable_kimi_error(
        openai.BadRequestError("bad request", response=bad_response, body=None)
    )


def test_kimi_streaming_chunks_are_joined_and_report_progress(
    tmp_path: Path,
    monkeypatch,
) -> None:
    image = tmp_path / "plan.png"
    image.write_bytes(b"not-a-real-image")
    rendered = [
        vision.RenderedCadView(
            image_id="block-1",
            source_name="plan",
            source_kind="named_block",
            deterministic_hint="plan",
            entity_count=10,
            relative_area=1.0,
            path=image,
        )
    ]

    class FakeStream:
        def __iter__(self):
            for content in ('{"furniture_labels":', '[],"uncertainties":[]}'):
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=SimpleNamespace(content=content))
                    ]
                )

        def close(self):
            return None

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=lambda **_: FakeStream())
            )

    events = []
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)

    result = vision._request_kimi_analysis(
        rendered,
        {"selected_plan_views": ["plan"]},
        api_key="test-key",
        base_url="https://example.invalid/v1",
        model="kimi-k3",
        reasoning_effort="low",
        phase="furniture_grounding",
        event_callback=lambda event, message, payload: events.append(event),
    )

    assert result == {"furniture_labels": [], "uncertainties": []}
    assert events == ["kimi_response_stream_started"]


def test_kimi_classified_plan_refines_ambiguous_multi_view_geometry(
    tmp_path: Path,
    monkeypatch,
) -> None:
    path = _generic_multi_view_dxf(tmp_path)
    initial = analyze_dxf(path)
    assert initial["selected_plan_views"] == []
    assert initial["bounds_metres"]["max"][0] > 10.0
    calls = []
    events = []

    def fake_request(rendered_views, analysis, **kwargs):
        calls.append((kwargs["phase"], analysis["selected_plan_views"]))
        return _vision_result(rendered_views)

    monkeypatch.setenv("MOONSHOT_API_KEY", "test-key")
    monkeypatch.setattr(vision, "_request_kimi_analysis", fake_request)

    refined = vision.enrich_analysis_with_cad_vision(
        path,
        initial,
        tmp_path / "reference",
        event_callback=lambda event, message, payload: events.append(event),
    )

    assert refined["selected_plan_views"] == ["drawing alpha"]
    assert refined["bounds_metres"]["max"] == [5.0, 4.0]
    assert refined["vision"]["status"] == "completed"
    assert refined["vision"]["semantic_authority"] == "kimi_visual"
    assert refined["vision"]["geometry_authority"] == "visual_guided_vector_snap"
    assert refined["vision"]["geometry_refined_from_visual_plan_selection"] is True
    assert calls == [
        ("view_discovery", []),
        ("semantic_grounding", ["drawing alpha"]),
        ("furniture_grounding", ["drawing alpha"]),
    ]
    assert events == [
        "cad_rendering_started",
        "cad_rendering_completed",
        "kimi_view_discovery_started",
        "kimi_semantic_grounding_started",
        "kimi_furniture_grounding_started",
        "kimi_visual_analysis_completed",
    ]


def test_visual_semantics_can_label_rooms_and_promote_supported_glazed_door() -> None:
    analysis = {
        "recognized": {
            "door_candidates": [],
            "window_candidates": [
                {
                    "candidate_id": "window-1",
                    "name": "CAD Window Candidate 1",
                    "sill_height": 0.05,
                    "height": 2.0,
                }
            ],
            "room_candidates": [
                {"candidate_id": "room-1", "name": "CAD Room Candidate 1"}
            ],
        },
        "derived_layout": {
            "components": [
                {
                    "kind": "window",
                    "name": "CAD Window Candidate 1",
                    "host": "CAD Exterior Shell",
                    "host_side": "south",
                    "distance_from_start": 1.0,
                    "width": 1.8,
                    "height": 2.0,
                    "sill_height": 0.05,
                },
                {
                    "kind": "space",
                    "name": "CAD Room Candidate 1",
                    "boundary": "cad_room_1",
                },
            ]
        },
    }
    result = {
        "opening_labels": [
            {
                "candidate_id": "window-1",
                "type": "glazed_door",
                "confidence": 0.82,
                "evidence": "The opening reaches the floor and has a full-height glazed panel.",
            }
        ],
        "room_labels": [
            {
                "candidate_id": "room-1",
                "use": "bathroom",
                "confidence": 0.72,
                "evidence": "A toilet and wash basin are visible.",
            }
        ],
        "drawing_assessment": {},
        "roof": {},
        "uncertainties": [],
    }

    vision._apply_visual_semantics(analysis, result)

    components = analysis["derived_layout"]["components"]
    assert components[0]["kind"] == "door"
    assert components[0]["sill_height"] == 0.0
    assert components[0]["operation_type"] == "SLIDING_TO_LEFT"
    assert components[1]["name"] == "CAD Bathroom 1"
    assert analysis["recognized"]["window_candidates"][0][
        "generation_classification"
    ] == "glazed_door"


def test_visual_opening_inventory_replaces_wrong_vector_count_and_position() -> None:
    analysis = {
        "generation_defaults": {"storey_height": 3.0},
        "recognized": {
            "building_outline": {
                "points": [[0.0, 0.0], [10.0, 0.0], [10.0, 8.0], [0.0, 8.0]]
            },
            "door_candidates": [],
            "window_candidates": [
                {
                    "candidate_id": "window-1",
                    "name": "Wrong Central Window",
                    "classification": "window",
                    "side": "bottom",
                    "start": [4.0, 0.0],
                    "end": [6.0, 0.0],
                    "width": 2.0,
                    "height": 1.2,
                    "sill_height": 0.9,
                    "confidence": 0.9,
                    "generation_ready": True,
                }
            ],
            "room_candidates": [],
        },
        "derived_layout": {
            "components": [
                {
                    "kind": "wall_path",
                    "name": "CAD Exterior Shell",
                    "closed": True,
                },
                {
                    "kind": "window",
                    "name": "Wrong Central Window",
                    "host": "CAD Exterior Shell",
                    "host_side": "south",
                    "distance_from_start": 5.0,
                    "width": 2.0,
                    "height": 1.2,
                    "sill_height": 0.9,
                },
            ]
        },
    }
    result = {
        "opening_labels": [],
        "opening_observations": [
            {
                "observation_id": "south-1",
                "image_id": "front",
                "side": "south",
                "type": "window",
                "position_ratio": 0.2,
                "width_ratio": 0.15,
                "sill_ratio": 0.3,
                "height_ratio": 0.4,
                "confidence": 0.92,
                "evidence": "left facade window",
            },
            {
                "observation_id": "south-2",
                "image_id": "front",
                "side": "south",
                "type": "window",
                "position_ratio": 0.8,
                "width_ratio": 0.15,
                "sill_ratio": 0.3,
                "height_ratio": 0.4,
                "confidence": 0.91,
                "evidence": "right facade window",
            },
        ],
        "room_labels": [],
        "furniture_labels": [],
        "drawing_assessment": {},
        "roof": {},
        "uncertainties": [],
    }

    vision._apply_visual_semantics(analysis, result)

    candidates = analysis["recognized"]["window_candidates"]
    assert len(candidates) == 2
    assert [candidate["width"] for candidate in candidates] == [1.5, 1.5]
    assert [
        (candidate["start"][0] + candidate["end"][0]) / 2.0
        for candidate in candidates
    ] == [2.0, 8.0]
    openings = [
        component
        for component in analysis["derived_layout"]["components"]
        if component.get("kind") == "window"
    ]
    assert [component["distance_from_start"] for component in openings] == [2.0, 8.0]


def test_visual_openings_reverse_facade_direction_and_ignore_gable_fanlight() -> None:
    analysis = {
        "generation_defaults": {"storey_height": 2.1},
        "recognized": {
            "building_outline": {
                "points": [[0.0, 0.0], [10.0, 0.0], [10.0, 8.0], [0.0, 8.0]]
            },
            "door_candidates": [],
            "window_candidates": [
                {
                    "candidate_id": "rear-large",
                    "name": "Rear Large",
                    "classification": "window",
                    "side": "top",
                    "start": [2.0, 8.0],
                    "end": [4.0, 8.0],
                    "width": 2.0,
                    "height": 1.2,
                    "sill_height": 0.91,
                    "confidence": 0.9,
                    "generation_ready": True,
                },
                {
                    "candidate_id": "rear-small",
                    "name": "Rear Small",
                    "classification": "window",
                    "side": "top",
                    "start": [8.5, 8.0],
                    "end": [9.5, 8.0],
                    "width": 1.0,
                    "height": 0.7,
                    "sill_height": 1.1,
                    "confidence": 0.9,
                    "generation_ready": True,
                },
            ],
            "room_candidates": [],
        },
        "derived_layout": {
            "components": [
                {
                    "kind": "wall_path",
                    "name": "CAD Exterior Shell",
                    "closed": True,
                },
                {"kind": "window", "name": "Rear Large"},
                {"kind": "window", "name": "Rear Small"},
            ]
        },
    }
    result = {
        "opening_labels": [],
        "opening_observations": [
            {
                "observation_id": "north-small",
                "image_id": "rear",
                "side": "north",
                "type": "window",
                "position_ratio": 0.9,
                "width_ratio": 0.1,
                "sill_ratio": 0.52,
                "height_ratio": 0.34,
                "confidence": 0.9,
                "evidence": "small rear window",
            },
            {
                "observation_id": "north-large",
                "image_id": "rear",
                "side": "north",
                "type": "window",
                "position_ratio": 0.35,
                "width_ratio": 0.2,
                "sill_ratio": 0.43,
                "height_ratio": 0.57,
                "confidence": 0.9,
                "evidence": "large rear window",
            },
            {
                "observation_id": "north-fanlight",
                "image_id": "rear",
                "side": "north",
                "type": "window",
                "position_ratio": 0.5,
                "width_ratio": 0.15,
                "sill_ratio": 0.85,
                "height_ratio": 0.5,
                "confidence": 0.9,
                "evidence": "gable fanlight above the wall plate",
            },
        ],
        "room_labels": [],
        "furniture_labels": [],
        "drawing_assessment": {},
        "roof": {},
        "uncertainties": [],
    }

    vision._apply_visual_semantics(analysis, result)

    candidates = analysis["recognized"]["window_candidates"]
    assert len(candidates) == 2
    assert all(candidate["visual_position_reversed"] for candidate in candidates)
    assert [candidate["candidate_id"] for candidate in candidates] == [
        "rear-large",
        "rear-small",
    ]
    openings = [
        component
        for component in analysis["derived_layout"]["components"]
        if component.get("kind") == "window"
    ]
    assert len(openings) == 2
    assert all(
        component["sill_height"] + component["height"] <= 2.1
        for component in openings
    )
    assert len(analysis["recognized"]["visual_opening_observations"]) == 3


def test_validation_ignores_incomplete_semantic_labels() -> None:
    rendered = [
        vision.RenderedCadView(
            image_id="block-1",
            source_name="plan",
            source_kind="named_block",
            deterministic_hint="plan",
            entity_count=10,
            relative_area=1.0,
            path=Path("plan.png"),
        )
    ]
    analysis = {
        "recognized": {
            "door_candidates": [],
            "window_candidates": [],
            "room_candidates": [{"candidate_id": "room-1"}],
        }
    }
    result = _vision_result(rendered)
    result["room_labels"] = [
        {
            "candidate_id": "room-1",
            "confidence": 0.8,
            "evidence": "Visible room boundary",
        }
    ]

    validated = vision._validated_result(result, rendered, analysis)

    assert validated["room_labels"] == []


def test_visual_furniture_is_mapped_to_deterministic_ifc_components() -> None:
    analysis = {
        "bounds_metres": {"max": [10.0, 8.0]},
        "recognized": {
            "door_candidates": [],
            "window_candidates": [],
            "room_candidates": [
                {
                    "candidate_id": "room-1",
                    "suggested_use": "bathroom",
                    "points": [[0.0, 6.0], [2.0, 6.0], [2.0, 8.0], [0.0, 8.0]],
                }
            ],
        },
        "derived_layout": {"components": []},
    }
    result = {
        "opening_labels": [],
        "room_labels": [],
        "furniture_labels": [
            {
                "candidate_id": "furniture-1",
                "plan_image_id": "block-1",
                "type": "bed",
                "center_x_ratio": 0.75,
                "center_y_ratio": 0.6,
                "length_ratio": 0.2,
                "width_ratio": 0.15,
                "rotation_degrees": 90.0,
                "confidence": 0.9,
                "evidence": "A double bed is clearly visible in plan.",
            },
            {
                "candidate_id": "furniture-2",
                "plan_image_id": "block-1",
                "type": "toilet",
                "center_x_ratio": 0.4,
                "center_y_ratio": 0.8,
                "length_ratio": 0.06,
                "width_ratio": 0.06,
                "rotation_degrees": 0.0,
                "confidence": 0.88,
                "evidence": "A toilet pan is visible in the bathroom.",
            },
        ],
        "drawing_assessment": {},
        "roof": {},
        "uncertainties": [],
    }

    vision._apply_visual_semantics(analysis, result)

    components = analysis["derived_layout"]["components"]
    assert len(components) == 2
    assert components[0]["kind"] == "furniture"
    assert components[0]["furniture_type"] == "bed"
    assert components[0]["ifc_class"] == "IfcFurnishingElement"
    assert components[0]["position"] == {"kind": "xy", "x": 7.5, "y": 4.8}
    assert components[0]["rotation_degrees"] == 90.0
    assert components[1]["ifc_class"] == "IfcSanitaryTerminal"
    assert components[1]["predefined_type"] == "TOILETPAN"
    assert components[1]["position"]["x"] == 1.7
    assert len(analysis["recognized"]["furniture_candidates"]) == 2
    assert analysis["recognized"]["furniture_candidates"][1][
        "placement_adjusted_to_room"
    ] is True
