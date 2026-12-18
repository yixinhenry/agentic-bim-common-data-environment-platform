import json
from pathlib import Path

import ezdxf
import ifcopenshell
import pytest
from shapely.geometry import box

from bim_multi.coordination import read_scene, sample_scene
from bim_multi.layout import Floor, _walls
from bim_multi.layout_commands import parse_layout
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
    for edit in parse_layout("给 N01 增加 5 平方米，门向北移动 30 厘米，东翼走道加宽到2.4米"):
        state = floor.solve(state, edit)
    result = floor.render(state, {})
    assert floor.areas(state)["N01"] == pytest.approx(floor.areas({})["N01"] + 5)
    assert result["points"]["N01"][1] == pytest.approx(base["points"]["N01"][1] + 0.3)
    assert result["layout"]["corridors"][1]["width"] == 2.4
    assert (
        _walls(result).symmetric_difference(floor.walls).intersection(box(*fixed["cores"][0])).area
        < 1e-5
    )
    assert result["slab"] == base["slab"]
    assert "layout" not in base
    with pytest.raises(ValueError):
        parse_layout("把核心筒向东移动1米")
    with pytest.raises(ValueError):
        floor.solve(state, parse_layout("Enlarge N01 by 200 m²")[0])


def test_balancing_shares_area_only_between_neighbors_and_exports_plan():
    floor = Floor(sample_scene())
    state = floor.solve({}, parse_layout("让所有房间面积平均一点")[0])
    areas = floor.areas(state)
    assert areas["E05"] == pytest.approx(areas["E07"])
    assert sum(areas.values()) == pytest.approx(sum(floor.areas({}).values()))
    result = floor.render(state, {})
    data = json.loads(handoff(result, "json"))
    assert data["spread"] < data["previousSpread"]
    model = ifcopenshell.file.from_string(handoff(result, "plan").decode())
    assert len(model.by_type("IfcDoor")) == 18
    assert len(model.by_type("IfcSpace")) == 22
    assert len(model.by_type("IfcRelSpaceBoundary")) == 36
    assert all(r.RepresentationType == "Curve2D" for r in model.by_type("IfcShapeRepresentation"))


def test_single_prompt_balances_groups_live_as_one_edit():
    base = sample_scene()
    ch = PreviewChannel((None, "ARC"))
    ch.show("sample", base)
    ch.set_visible(True)
    try:
        ch.request("让所有房间的面积平均一点。")
        frames = {}
        current = ch.snapshot("")
        while current["live"]["state"] == "running":
            live = current["live"]
            if live["phase"].startswith("Adjusting rooms") and "scene" in current:
                layout = current["scene"]["layout"]
                changed = frozenset(s["id"] for s in layout["spaces"] if s["moved"])
                frames.setdefault(changed, set()).add(layout["spread"])
                assert current["scene"]["structure"] == base["structure"]
            current = ch.snapshot(str(current["version"]), current["revision"])
        assert current["live"]["state"] == "complete"
        assert len(frames) == 2 and all(len(values) > 1 for values in frames.values())
        completed = ch.source["layout"]
        assert completed["spread"] < completed["previousSpread"]
        ch.set_visible(False)
        ch.request("撤销")
        current = ch.snapshot("")
        while current["live"] is None:
            current = ch.snapshot(str(current["version"]), current["revision"])
        assert current["live"]["state"] == "complete"
        assert ch.source["layout"]["spread"] == completed["previousSpread"]
    finally:
        ch.close()


def test_layout_stream_undo_cancel_and_stale_export():
    ch = PreviewChannel((None, "ARC"))
    ch.show("sample", sample_scene())
    ch.set_visible(True)
    ch.request("Move the N01 door north by 0.4 m")
    pending = ch.snapshot("")
    while pending["live"]["state"] == "running" and not pending.get("scene", {}).get("layout"):
        pending = ch.snapshot(str(pending["version"]), pending["revision"])
    assert pending["live"]["state"] == "running"
    assert pending["live"]["events"]
    ch.cancel(ch.version)
    assert "layout" not in ch.source
    ch.set_visible(False)
    for request in ("Enlarge N01 by 4 m²", "undo"):
        ch.request(request)
        current = ch.snapshot("")
        while current["live"] is None:
            current = ch.snapshot(str(current["version"]), current["revision"])
        assert current["live"]["state"] == "complete"
    assert ch.source["points"]["N01"] == sample_scene()["points"]["N01"]
    with pytest.raises(ValueError):
        ch.export(pending["version"], "plan")
    ch.close()


def test_layout_unknown_paraphrase_uses_constrained_tool():
    def choose(agent, tool, instruction, evidence, choices):
        assert tool == "layout_intent" and evidence["flat_ids"] == ("N01",)
        return {"action": "grow"}

    assert parse_layout("Make N01 a bit more generous", choose)[0].value == 5
    assert parse_layout("Show the MEP plan for the second floor") is None


def test_optional_local_ifc_layout():
    # Optional local integration fixture, never distributed with the public project.
    path = Path(__file__).parents[1] / "data/layout_examples/Experiment-3.ifc"
    if not path.is_file():
        pytest.skip("Local IFC example absent")
    src = read_ifc_scene(path, "demo")
    floor = IfcFloor(src)
    assert len(src["structure"]["columns"]) == 22 and len(floor.locks) == 19
    state = {}
    aliases = {s["number"]: k for k, s in floor.rooms.items()}
    for phrase in (
        "让所有房间的面积平均一点。",
        "把房间A和房间I之间的隔墙向东移0.4米",
        "房间C的门向南移动30厘米",
        "加宽走廊30厘米",
    ):
        state = floor.solve(state, parse_layout(phrase, aliases=aliases)[0])
    study = floor.render(state, {})
    assert study["layout"]["spread"] < src["layout"]["spread"]
    assert study["layout"]["missing"] == ["AAAAA", "D", "I"]
    assert all(floor.wall(k, state) == floor.walls[k] for k in floor.locks)
    model = ifcopenshell.file.from_string(handoff(study, "plan").decode())
    assert len(model.by_type("IfcSpace")) == 12 and len(model.by_type("IfcDoor")) == 8
    assert {d.GlobalId for d in model.by_type("IfcDoor")} == {
        d["sourceGuid"] for d in floor.doors.values()
    }
