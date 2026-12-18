import json
import os
from types import SimpleNamespace
from pathlib import Path

import ezdxf
import ifcopenshell
import pytest
from shapely.geometry import box

from bim_multi.coordination import read_scene, sample_scene
from bim_multi.layout import Edit, Floor, _walls
from bim_multi.live_design import DesignError
from bim_multi.layout_ifc import handoff
from bim_multi.layout_import import IfcFloor, read_ifc_scene
from bim_multi.preview_channel import PreviewChannel


def test_structure_comes_from_input_and_no_columns_are_invented(tmp_path):
    doc = ezdxf.new(units=6)
    ms = doc.modelspace()
    ms.add_line((1, 1), (18, 10))
    path = tmp_path / "floor.dxf"
    doc.saveas(path)
    assert not read_scene(path, "drawing")["structure"]["columns"]
    column = doc.blocks.new("S-COLUMN")
    column.add_lwpolyline([(0, 0), (0.5, 0), (0.5, 0.5), (0, 0.5)], close=True)
    ms.add_blockref("S-COLUMN", (3, 5))
    ms.add_line((3.25, 1), (3.25, 10), dxfattribs={"layer": "S-GRID"})
    ms.add_lwpolyline([(6, 3), (9, 3), (9, 6), (6, 6)], close=True, dxfattribs={"layer": "A-CORE"})
    doc.saveas(path)
    fixed = read_scene(path, "drawing")["structure"]
    assert fixed["columns"] == [[3, 5, 3.5, 5.5]]
    assert fixed["grid"] == [[3.25, 1, 3.25, 10]]
    assert fixed["cores"] == [[6, 3, 9, 6]]
    assert not fixed["demo"]


def test_hk18_movable_geometry_and_fixed_regions():
    base = sample_scene()
    fixed = base["structure"]
    assert fixed["demo"] and len(fixed["columns"]) == 4 and fixed["lifts"] == 2
    floor = Floor(base)
    state = {}
    for edit in (
        Edit("wall", ("N01", "N02"), value=0.5),
        Edit("door", ("N01",), value=0.3),
        Edit("corridor", wing="E", value=0.5),
    ):
        state = floor.solve(state, edit)
    result = floor.render(state, {})
    assert floor.areas(state)["N01"] == pytest.approx(floor.areas({})["N01"] + 0.5 * (floor.trim - floor.entrance))
    assert result["points"]["N01"][1] == pytest.approx(base["points"]["N01"][1] + 0.3)
    assert result["layout"]["corridors"][1]["width"] == 2.4
    assert (
        _walls(result).symmetric_difference(floor.walls).intersection(box(*fixed["cores"][0])).area
        < 1e-5
    )
    assert result["slab"] == base["slab"]
    assert "layout" not in base
    with pytest.raises(ValueError):
        floor.solve(state, Edit("wall", ("N01", "E05"), value=1))
    with pytest.raises(ValueError):
        floor.solve(state, Edit("wall", ("N01", "N02"), value=10))


def test_shared_wall_redistributes_area_and_exports_plan():
    floor = Floor(sample_scene())
    state = floor.solve({}, Edit("wall", ("E05", "E06"), value=0.3))
    areas = floor.areas(state)
    assert areas["E05"] > floor.areas({})["E05"]
    assert areas["E07"] == floor.areas({})["E07"]
    assert sum(areas.values()) == pytest.approx(sum(floor.areas({}).values()))
    result = floor.render(state, {})
    data = json.loads(handoff(result, "json"))
    assert data["spread"] < data["previousSpread"]
    model = ifcopenshell.file.from_string(handoff(result, "plan").decode())
    assert len(model.by_type("IfcDoor")) == 18
    assert len(model.by_type("IfcSpace")) == 22
    assert len(model.by_type("IfcRelSpaceBoundary")) == 36
    assert all(r.RepresentationType == "Curve2D" for r in model.by_type("IfcShapeRepresentation"))


def test_optional_local_ifc_layout():
    # Optional local integration fixture, never distributed with the public project.
    path = Path(os.environ.get("BIM_TEST_LAYOUT_IFC", ""))
    if not path.is_file():
        pytest.skip("Local IFC example absent")
    src = read_ifc_scene(path, "demo")
    floor = IfcFloor(src)
    assert len(src["structure"]["columns"]) == 22 and len(floor.locks) == 19
    state = {}
    for edit in (
        Edit("wall", ("A", "I"), value=-2.75),
        Edit("door", ("C",), value=-0.3),
        Edit("corridor", value=0.3),
    ):
        state = floor.solve(state, edit)
    study = floor.render(state, {})
    assert study["layout"]["spread"] < src["layout"]["spread"]
    assert study["layout"]["missing"] == ["AAAAA", "D", "I"]
    assert all(floor.wall(k, state) == floor.walls[k] for k in floor.locks)
    model = ifcopenshell.file.from_string(handoff(study, "plan").decode())
    assert len(model.by_type("IfcSpace")) == 12 and len(model.by_type("IfcDoor")) == 8
    assert {d.GlobalId for d in model.by_type("IfcDoor")} == {
        d["sourceGuid"] for d in floor.doors.values()
    }


def call(name, **args):
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps(args)))


class LayoutTools:
    def __init__(self, *turns):
        self.turns = iter(turns)
        self.observations = []
        self.requests = []

    def __call__(self, agent, tool, instruction, evidence, choices):
        assert agent == "Planner" and "layout" in choices["action"]
        self.requests.append(evidence["request"])
        return {"action": "layout", "height_m": "unspecified", "storeys": "unspecified"}

    def call_tools(self, agent, messages, functions):
        assert agent in ("Layout", "Layout review")
        assert {f["name"] for f in functions} == {
            "move_partition", "move_door", "change_corridor", "finish"
        }
        self.observations.append(json.loads(messages[-1]["content"]))
        result = next(self.turns)
        if isinstance(result, Exception):
            raise result
        return result

    def close(self):
        pass


def wait_for_layout(channel):
    current = channel.snapshot("")
    while not current.get("live") or current["live"]["state"] == "running":
        assert current.get("live") or current["status"] == "Generating…"
        current.update(channel.snapshot(str(current["version"]), current["revision"]))
    return current["live"]


@pytest.mark.parametrize("cm", [31, 54])
def test_same_prompt_applies_only_model_offsets_and_reviews_actual_geometry(cm):
    prompt = "让所有房间的面积平均一点。"
    model = LayoutTools(
        [call("move_partition", target="E05|E06", offset_m=cm / 100)],
        [call("finish", outcome="done")],
    )
    base = sample_scene()
    ch = PreviewChannel((None, "ARC"), tools_factory=lambda: model)
    ch.show("plan", base)
    ch.set_visible(cm == 31)
    try:
        ch.request(prompt)
        live = wait_for_layout(ch)
        assert live["state"] == "complete", live["phase"]
        assert live["layoutRequests"] == 2 and model.requests == [prompt]
        first, review = model.observations
        assert first["request"] == prompt and first["tool_results"] == []
        assert review["tool_results"][0]["accepted"]
        assert review["current"]["area_m2"]["E05"] == pytest.approx(
            first["current"]["area_m2"]["E05"] + 6.45 * cm / 100, abs=0.001
        )
        assert {s["id"] for s in ch.source["layout"]["spaces"] if s["moved"]} == {"E05", "E06"}
        assert ch.source["structure"] == base["structure"]
        ch.set_visible(False)
        ch.request("撤销")
        assert wait_for_layout(ch)["state"] == "complete"
        assert model.requests == [prompt]
        assert {s["id"]: s["area"] for s in ch.source["layout"]["spaces"]} == first["current"]["area_m2"]
    finally:
        ch.close()


def test_model_receives_rejections_and_can_revise_before_committing():
    model = LayoutTools(
        [call("move_partition", target="N01|N02", offset_m=50)],
        [call("move_door", target="N01", offset_m=0.2),
         call("change_corridor", target="E", offset_m=0.15)],
        [call("finish", outcome="done")],
    )
    ch = PreviewChannel((None, "ARC"), tools_factory=lambda: model)
    base = sample_scene()
    ch.show("plan", base)
    try:
        ch.request("Move the entrance and widen the east corridor.")
        assert wait_for_layout(ch)["state"] == "complete"
        assert "rejected" in model.observations[1]["tool_results"][0]
        assert model.observations[1]["current"] == model.observations[0]["current"]
        assert ch.source["points"]["N01"][1] == pytest.approx(base["points"]["N01"][1] + 0.2)
        assert model.observations[2]["current"]["corridor_width_m"]["E"] == 2.05
        ch.request("undo")
        assert wait_for_layout(ch)["state"] == "complete"
        assert ch.source["points"]["N01"] == base["points"]["N01"]
    finally:
        ch.close()


def test_no_local_layout_fallback_on_missing_key_or_interrupted_model(monkeypatch):
    from bim_multi import config

    monkeypatch.setattr(config, "API_KEY", "")
    prompt = "让所有房间的面积平均一点。"
    base = sample_scene()
    ch = PreviewChannel((None, "ARC"))
    ch.show("plan", base)
    assert "API_KEY" in ch.request(prompt)
    assert ch.source is base
    ch.close()
    model = LayoutTools(
        [call("move_partition", target="E05|E06", offset_m=0.5)],
        DesignError("Model unavailable"),
    )
    ch = PreviewChannel((None, "ARC"), tools_factory=lambda: model)
    ch.show("plan", base)
    ch.set_visible(True)
    ch.request(prompt)
    assert wait_for_layout(ch)["state"] == "failed"
    assert ch.source is base and ch.snapshot("")["scene"] is base
    ch.close()


def test_layout_stream_cancel_and_stale_export():
    model = LayoutTools([call("move_door", target="N01", offset_m=0.4)])
    ch = PreviewChannel((None, "ARC"), tools_factory=lambda: model)
    ch.show("plan", sample_scene())
    ch.set_visible(True)
    try:
        ch.request("Move the N01 door north by 0.4 m")
        pending = ch.snapshot("")
        while pending["live"]["state"] == "running" and not pending["scene"].get("layout"):
            pending.update(ch.snapshot(str(pending["version"]), pending["revision"]))
        assert pending["live"]["state"] == "running"
        assert pending["live"]["events"] and pending["scene"]["layout"]
        ch.cancel(ch.version)
        assert "layout" not in ch.source
        with pytest.raises(ValueError):
            ch.export(pending["version"], "plan")
    finally:
        ch.close()


def test_arc_wip_query_does_not_load_a_plan_or_expand_access():
    from bim_multi.domain import CDEState, ProjectRole

    class ProjectTools(LayoutTools):
        def __call__(self, agent, tool, instruction, evidence, choices):
            assert tool == "route_arc_request"
            self.requests.append(evidence["request"])
            return {"action": "project"}

    model = ProjectTools()
    ch = PreviewChannel((7, ProjectRole.ARC_MOD_SHELL.value), tools_factory=lambda: model)
    prompt = "Report current room areas."

    def unexpected_read():
        pytest.fail("An ordinary WIP query must not load a layout")

    try:
        ch.select_models((("ARC", CDEState.SHARED),))
        assert ch.request_wip_layout(prompt, "layout-a", unexpected_read) is None
        assert model.requests == []
        ch.select_models((("ARC", CDEState.WIP),))
        assert ch.request_wip_layout(prompt, "layout-a", unexpected_read) is None
        assert model.requests == [prompt] and ch.key is None
    finally:
        ch.close()


def test_project_viewer_starts_empty_and_never_lists_other_project_files(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from bim_multi import config, generation_ui, projects, storage, viewer_server

    db = tmp_path / "projects.db"
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(generation_ui, "DB_PATH", db)
    monkeypatch.setattr(viewer_server, "start_viewer_server", lambda _: "http://localhost")
    storage.init_db(db)
    (tmp_path / "layout_examples").mkdir()
    (tmp_path / "layout_examples" / "unrelated.ifc").touch()
    projects.create(db, config.PROJECTS_DIR, "New project")
    source = projects.create(db, config.PROJECTS_DIR, "Uploaded project")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=15)
    app.session_state["project_id"] = source
    app.run()
    assert any("IFC uploads" in c.value and "ARC-MOD-SHELL" in c.value for c in app.caption)
    assert not any(".ifc" in u.proto.type for u in app.get("file_uploader"))
    next(b for b in app.button if b.label == "ARC-MOD-SHELL").click().run()
    uploads = [u for u in app.get("file_uploader") if ".ifc" in u.proto.type]
    assert len(uploads) == 1 and "IFC" in uploads[0].label
    assert set(uploads[0].proto.type) == {".ifc", ".dwg", ".dxf"}
    uploads[0].upload("own.ifc", b"IFC").run()
    next(b for b in app.button if b.label == "Save ARC WIP").click().run()

    def choices():
        assert not app.exception
        return next(s for s in app.selectbox if s.label == "Drawing or model").options

    assert choices() == ["IFC · ARC · WIP", "IFC layout · ARC WIP · own.ifc"]
    previous = app.session_state["_generation"]
    # The default upload selection is the ordinary WIP viewer. A layout request
    # must reach the study without asking the user to switch views manually.
    assert previous.key is None
    model = LayoutTools(
        [call("move_partition", target="E05|E06", offset_m=0.4)],
        [call("finish", outcome="done")],
    )
    monkeypatch.setattr(previous, "_factory", lambda: model)
    monkeypatch.setattr("bim_multi.layout_import.read_ifc_scene", lambda *args: sample_scene())
    app.chat_input[-1].set_value("让所有房间的面积平均一点").run()
    assert not app.exception and model.requests == ["让所有房间的面积平均一点"]
    assert next(s for s in app.selectbox if s.label == "Drawing or model").index == 1
    assert wait_for_layout(previous)["state"] == "complete"
    assert Path(storage.model_slots(db, source)[("ARC", "WIP")]["path"]).read_bytes() == b"IFC"
    projects_menu = next(s for s in app.selectbox if s.key == "project-selector")
    projects_menu.select_index(1 - projects_menu.index).run()
    assert choices() == []
    assert previous._closed and app.session_state["_generation"].source is None
    app.session_state["_generation"].close()
