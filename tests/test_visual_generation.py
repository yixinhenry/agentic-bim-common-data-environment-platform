from __future__ import annotations

from pathlib import Path
from threading import Event

import ezdxf
import ifcopenshell
import pytest
from shapely.geometry import Polygon

from bim_multi.cad_import.analysis import analyze_dxf
from bim_multi.coordination import (
    Clearance,
    intersections,
    read_scene,
    sample_scene,
    validate_request,
)
from bim_multi.design_brief import Brief
from bim_multi.live_design import DesignError, run_design
from bim_multi.preview_channel import PreviewChannel, find_channel
from bim_multi.preview_ifc import preview_ifc, read_models
from bim_multi.service_layout import Layout, check_architecture, check_connections


class TestTools:
    def __call__(self, agent, tool, instruction, evidence, choices):
        return {k: v[0] for k, v in choices.items()}

    def close(self):
        pass


def generate(scene, mode, count=1):
    return run_design(
        scene, Brief(mode, count), TestTools(), lambda *args: None, Event()
    )[0]


def wait_for(channel, predicate):
    result = channel.snapshot("")
    while not predicate(result["live"]):
        assert result["live"]["state"] == "running", result["live"]["phase"]
        change = channel.snapshot(str(result["version"]), result["revision"])
        assert change["revision"] > result["revision"]
        result = change
    return result["live"]


def test_plan_before_ifc_and_independent_generation():
    plan = sample_scene()
    assert not plan["mode"] and not plan["runs"]
    assert len(plan["zones"]) == 18
    assert Polygon(plan["slab"][0]).area == pytest.approx(1456.9074)
    arc = generate(plan, "arc")
    assert arc["walls"] and not arc["runs"] and not arc["steps"]
    mixed = generate(plan, "mep")
    assert not plan["mode"] and not arc["runs"]
    assert mixed["lines"] == arc["lines"] == plan["lines"]
    expected = {p for p in plan["points"] if p[0] in "NESW" and p[1:].isdigit()}
    for system in ("Air", "Water", "Power"):
        assert {
            r["target"] for r in mixed["runs"] if r["system"] == system and r["target"]
        } == expected
    assert mixed["steps"][0]["hits"]
    assert not mixed["steps"][-1]["hits"]
    for step in mixed["steps"]:
        assert step["hits"] == intersections(mixed["runs"], step["levels"])
    with pytest.raises(ValueError):
        generate(plan, "unrelated")


def test_scoped_preview_rejects_stale_updates_and_does_not_cross_sessions():
    first = PreviewChannel((42, "ARC"), tools_factory=TestTools)
    second = PreviewChannel((42, "ARC"))
    assert find_channel(first.token) is first
    assert find_channel("unknown") is None
    first.set_visible(True)
    first.show("a", sample_scene())
    before = first.snapshot("")
    assert before["scene"]["mode"] is None
    assert second.snapshot("")["scene"] is None
    assert "scene" not in first.snapshot(str(before["version"]))
    first.show("b", sample_scene())
    with pytest.raises(ValueError):
        first.start(before["version"], Brief("arc", 1))
    result = first.start(first.version, Brief("arc", 1))
    wait_for(first, lambda x: x["state"] == "complete")
    with pytest.raises(ValueError):
        first.export(before["version"], "both")
    with pytest.raises(ValueError):
        first.export(result["version"], "mep")
    first.close()
    assert find_channel(first.token) is None
    assert find_channel(second.token) is second
    second.close()


def test_exports_are_discipline_specific_and_share_coordinates(tmp_path: Path):
    plan = generate(sample_scene(), "mep")
    paths = {}
    for layer in ("arc", "mep", "both"):
        path = tmp_path / f"{layer}.ifc"
        path.write_bytes(preview_ifc(plan, layer))
        model = ifcopenshell.open(str(path))
        assert bool(model.by_type("IfcWall")) is (layer != "mep")
        assert bool(model.by_type("IfcSlab")) is (layer != "mep")
        for kind in ("IfcPipeSegment", "IfcDuctSegment", "IfcCableCarrierSegment"):
            assert bool(model.by_type(kind)) is (layer != "arc")
        if layer != "both":
            paths[layer.upper()] = path
    projected = read_models(paths)
    assert projected["bounds"] == list(plan["bounds"])
    assert {m["kind"] for m in projected["meshes"]} == {"arc", "mep"}
    with pytest.raises(ValueError):
        generate(projected, "arc")
    with pytest.raises(ValueError):
        preview_ifc(projected, "arc")


def test_ordinary_cad_finds_clear_span_and_preserves_open_wall_lines(tmp_path: Path):
    file = tmp_path / "plan.dxf"
    doc = ezdxf.new("R2010", units=4)
    ms = doc.modelspace()
    ms.add_lwpolyline(
        [(0, 0), (7000, 0), (7000, 6000), (0, 6000)],
        close=True,
        dxfattribs={"layer": "A-OUTLINE"},
    )
    for y in (0, 200):
        ms.add_line((0, y), (7000, y), dxfattribs={"layer": "A-WALL"})
    doc.saveas(file)
    data = read_scene(file, "plan", analyze_dxf(file))
    assert not data["automatic"] and data["walls"]
    for bad in ([], [[0, 0]], [[0, 0], [100, 0]], [[0, 0], [1, float("nan")]]):
        with pytest.raises(ValueError):
            validate_request(data, "mep", bad)
    result = generate(data, "mep")
    assert len(result["runs"]) == 3
    assert not result["steps"][-1]["hits"]
    assert (
        len(
            ifcopenshell.file.from_string(preview_ifc(result, "mep").decode()).by_type(
                "IfcDistributionElement"
            )
        )
        == 3
    )


def test_checkbox_keeps_preference_but_replaces_channel_on_role_change():
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_string("""
import streamlit as st
from bim_multi.generation_ui import toggle
from bim_multi.domain import ProjectRole

if st.button("Change role"):
    st.session_state["role"] = ProjectRole.PM_BIM
    st.rerun()
toggle(1, st.session_state.get("role", ProjectRole.CL_REP))
""").run()
    assert not app.exception
    assert app.checkbox[0].label == "Visualize generation"
    assert not app.checkbox[0].value
    app.checkbox[0].check().run()
    previous = app.session_state["_generation"]
    app.button[0].click().run()
    assert not app.exception
    current = app.session_state["_generation"]
    assert app.checkbox[0].value
    assert previous.scope != current.scope
    assert find_channel(previous.token) is None
    assert find_channel(current.token) is current
    app.checkbox[0].uncheck().run()
    assert find_channel(current.token) is current
    assert app.session_state["_generation"] is current
    assert current.snapshot("")["visualize"] is False


def test_reloaded_viewer_replaces_previous_channel_class(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from bim_multi import generation_ui

    app = AppTest.from_string("""
from bim_multi.domain import ProjectRole
from bim_multi.generation_ui import toggle
toggle(1, ProjectRole.ARC_MOD_SHELL)
""").run()
    app.checkbox[0].check().run()
    old = app.session_state["_generation"]

    class ReloadedChannel(PreviewChannel):
        pass

    monkeypatch.setattr(generation_ui, "PreviewChannel", ReloadedChannel)
    app.run()
    current = app.session_state["_generation"]
    assert not app.exception and app.checkbox[0].value
    assert isinstance(current, ReloadedChannel) and current.scope == old.scope
    assert find_channel(old.token) is None
    current.close()


def test_real_progress_exposes_only_finished_tools_and_cancels_stale_work():
    blocked, release, closed = Event(), Event(), Event()

    class BlockWater(TestTools):
        def __call__(self, agent, *args):
            if agent == "Water":
                blocked.set()
                assert release.wait(8)
            return super().__call__(agent, *args)

        def close(self):
            closed.set()

    channel = PreviewChannel((4, "ARC"), tools_factory=BlockWater)
    channel.set_visible(True)
    channel.show("a", sample_scene())
    try:
        job = channel.start(channel.version, Brief("mep", 2))
        assert blocked.wait(5)
        live = wait_for(channel, lambda progress: len(progress["routes"]) > 0)
        assert live["agents"]["Water"]["state"] == "model"
        assert not any(run["system"] == "Water" for run in live["routes"])
        assert not live["walls"] and not live["placed"]
        with pytest.raises(ValueError):
            channel.export(job["version"], "arc")
        channel.set_visible(False)
        hidden = channel.snapshot("")
        assert hidden["live"] is None and hidden["status"] == "Generating…"
        assert hidden["version"] == job["version"]
        channel.set_visible(True)
        assert channel.snapshot("")["live"]["routes"]
        channel.show("b", sample_scene())
        release.set()
        assert closed.wait(5)
        assert channel.snapshot("")["live"] is None
        assert channel.key == "b"
    finally:
        release.set()
        channel.close()


def test_failed_tools_cannot_complete_or_export():
    class Failed(TestTools):
        def __call__(self, *args):
            raise DesignError("Service unavailable")

    channel = PreviewChannel((4, "ARC"), tools_factory=Failed)
    channel.set_visible(True)
    channel.show("a", sample_scene())
    channel.start(channel.version, Brief("arc", 2))
    live = wait_for(channel, lambda x: x["state"] == "failed")
    assert live["phase"] == "Service unavailable"
    with pytest.raises(ValueError):
        channel.export(channel.version, "arc")
    channel.close()


def test_chat_clarification_preserves_mode_and_builds_actual_levels():
    class Planner(TestTools):
        def __call__(self, agent, tool, instruction, evidence, choices):
            if agent == "Planner":
                if "second floor" in evidence["request"]:
                    assert "show_2d_mep" in choices["action"]
                    return {
                        "action": "show_2d_mep",
                        "storeys": "2",
                        "height_m": "unspecified",
                    }
                if not evidence["prior"]:
                    assert choices["storeys"] == ["unspecified"]
                    return {
                        "action": "mep",
                        "storeys": "unspecified",
                        "height_m": "unspecified",
                    }
                assert "3" in choices["storeys"] and "3.3" in choices["height_m"]
                return {"action": "continue", "storeys": "3", "height_m": "3.3"}
            return super().__call__(agent, tool, instruction, evidence, choices)

    channel = PreviewChannel((5, "ARC"), tools_factory=Planner)
    channel.set_visible(True)
    channel.show("hk18", sample_scene())
    assert "How many" in channel.request("HK18 2D to 3D with MEP")
    assert channel.snapshot("")["live"] is None
    assert "3-storey" in channel.request("三层，层高3.3米")
    live = wait_for(channel, lambda x: x["state"] == "complete")
    assert live["built"] == 3 and live["mode"] == "mep"
    channel.set_visible(False)
    assert not channel.snapshot("")["live"]["events"]
    assert channel.snapshot("")["live"]["walls"] == live["walls"]
    version = channel.version
    assert "Updated" in channel.request("Show the MEP plan for the second floor")
    assert channel.version == version
    assert channel.snapshot("")["view"]["level"] == 2
    for layer in ("arc", "mep", "both"):
        model = ifcopenshell.file.from_string(
            channel.export(channel.version, layer).decode()
        )
        assert [s.Elevation for s in model.by_type("IfcBuildingStorey")] == [
            0.0,
            3.3,
            6.6,
        ]
        assert len(model.by_type("IfcWall")) == (0 if layer == "mep" else 3 * 52)
        assert len(model.by_type("IfcDistributionElement")) == (
            0 if layer == "arc" else 3 * 234
        )
        for kind in ("IfcAirTerminal", "IfcValve", "IfcOutlet"):
            assert len(model.by_type(kind)) == (0 if layer == "arc" else 3 * 18)
    channel.close()


def test_stop_does_not_wait_for_another_model_turn():
    entered, release = Event(), Event()

    class Delayed(TestTools):
        def __call__(self, agent, *args):
            assert agent != "Planner"
            entered.set()
            assert release.wait(5)
            return super().__call__(agent, *args)

    channel = PreviewChannel((5, "ARC"), tools_factory=Delayed)
    channel.set_visible(True)
    channel.show("a", sample_scene())
    try:
        channel.start(channel.version, Brief("arc", 4))
        assert entered.wait(5)
        assert "stopped" in channel.request("Stop")
        assert channel.snapshot("")["live"]["state"] == "stopped"
        with pytest.raises(ValueError):
            channel.export(channel.version, "arc")
    finally:
        release.set()
        channel.close()


def test_only_project_arc_roles_can_open_local_drawings():
    from bim_multi.domain import ROLE_PROFILES, Identity, ProjectRole
    from bim_multi.generation_ui import _can_open_drawing, save_drawing

    for role in ProjectRole:
        scope = (7, role.value)
        allowed = ROLE_PROFILES[role].identity is Identity.ARC
        assert _can_open_drawing(scope) is allowed
        if not allowed:
            # Reject before accessing, saving or converting the file.
            with pytest.raises(PermissionError):
                save_drawing(7, role, None)
    assert not _can_open_drawing((None, ProjectRole.ARC_MOD_SHELL.value))


def test_no_overlay_still_generates_and_exports_same_model():
    waiting, release = Event(), Event()

    class HoldWork(TestTools):
        def __call__(self, *args):
            waiting.set()
            assert release.wait(5)
            return super().__call__(*args)

    channel = PreviewChannel((12, "ARC"), tools_factory=HoldWork)
    try:
        channel.show("sample", sample_scene())
        channel.start(channel.version, Brief("arc", 2))
        assert waiting.wait(5)
        current = channel.snapshot("")
        assert current["scene"]["lines"]
        assert current["live"] is None and not current["visualize"]
        release.set()
        result = channel.snapshot(str(current["version"]), current["revision"])
        assert result["live"]["state"] == "complete"
        assert result["live"]["events"] == []
        exported = channel.export(channel.version, "arc")
        channel.set_visible(True)
        assert channel.export(channel.version, "arc") == exported
        assert channel.snapshot("")["live"]["built"] == 2
    finally:
        release.set()
        channel.close()


def test_annotated_floor_coordination_is_local_and_checked_before_repetition():
    events = []

    class AlternateNorth(TestTools):
        def __call__(self, agent, tool, instruction, evidence, choices):
            args = super().__call__(agent, tool, instruction, evidence, choices)
            if tool == "select_clearance" and evidence["zone"] == "N":
                args["layout"] = choices["layout"][-1]
            return args

    scene, content = run_design(
        sample_scene(),
        Brief("mep", 2, 3.3),
        AlternateNorth(),
        lambda *event: events.append(event),
        Event(),
    )
    assert len(scene["slab"]) == 9 and len(sample_scene()["slab"]) == 1
    assert sum(r.get("role") == "riser" for r in scene["runs"]) == 8
    assert sum(r.get("role") == "terminal" for r in scene["runs"]) == 54
    assert any(patch.get("rejected") for *_, patch in events)
    assert any(agent == "Review" and state == "model" for agent, state, *_ in events)
    patches = [patch["step"] for *_, patch in events if "step" in patch]
    assert patches == scene["steps"]
    assert len(patches) == 6 and not patches[-1]["hits"]
    for before, after in zip(patches, patches[1:]):
        assert len(after["hits"]) < len(before["hits"])
        keys = {k for k, v in after["levels"].items() if before["levels"][k] != v}
        assert len({k.split("/")[-1] if "/" in k else "Core" for k in keys}) == 1
    levels = patches[-1]["levels"]
    assert not check_architecture(scene, scene["runs"], levels)
    assert not intersections(scene["runs"], levels)
    assert not any(
        a == "Review"
        for a, *_ in events[next(i for i, e in enumerate(events) if "built" in e[-1]) :]
    )
    both = ifcopenshell.file.from_string(content.decode())
    exported = ifcopenshell.file.from_string(preview_ifc(scene, "mep").decode())
    for model in (both, exported):
        items = model.by_type("IfcDistributionElement")
        assert len([p for p in items if "/ offset /" in p.Name]) == 4
        assert len([p for p in items if "/ riser /" in p.Name]) == 16
    for slab in both.by_type("IfcSlab"):
        assert (
            len(slab.Representation.Representations[0].Items[0].SweptArea.InnerCurves)
            == 8
        )


def test_riser_contacts_and_terminal_disconnects_are_not_silently_approved():
    result = generate(sample_scene(), "mep", 2)
    levels = result["steps"][-1]["levels"]
    uncut = dict(result, slab=sample_scene()["slab"])
    issues = check_architecture(uncut, result["runs"], levels)
    assert len(issues) == 8 and all(issue == "riser opening" for _, issue in issues)
    broken = [
        r
        for r in result["runs"]
        if not (
            r["system"] == "Water" and r["role"] == "branch" and r["target"] == "N01"
        )
    ]
    layout = Layout(dict(sample_scene(), storeys=2))
    with pytest.raises(ValueError, match="Water has disconnected terminals"):
        check_connections(Clearance(broken), levels, layout)


def test_blocked_entry_does_not_produce_an_exportable_model():
    drawing = sample_scene()
    blocked = dict(
        drawing,
        walls=[*drawing["walls"], [[[-1.4, 10], [-0.9, 10], [-0.9, 12], [-1.4, 12]]]],
    )
    with pytest.raises(ValueError, match="access opening"):
        generate(blocked, "mep")
