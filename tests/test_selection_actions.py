from __future__ import annotations

from pathlib import Path

import ifcopenshell
import ifcopenshell.guid
import pytest

from bim_multi import storage
from bim_multi.domain import CDEState, Identity, ProjectRole
from bim_multi.selection_actions import (
    delete_selected_element,
    is_selected_element_delete_request,
)


def _project_with_furniture(tmp_path: Path) -> tuple[Path, int, int, Path, dict]:
    db_path = tmp_path / "app.db"
    storage.init_db(db_path)
    root = tmp_path / "project"
    path = root / "models" / "WIP" / "ARC.ifc"
    path.parent.mkdir(parents=True)
    project_id = storage.create_project(db_path, "Project", root)

    model = ifcopenshell.file(schema="IFC4")
    target = model.create_entity(
        "IfcFurnishingElement",
        GlobalId=ifcopenshell.guid.new(),
        Name="Chair 2",
    )
    model.create_entity(
        "IfcFurnishingElement",
        GlobalId=ifcopenshell.guid.new(),
        Name="Chair 1",
    )
    model.write(str(path))
    storage.upsert_model_slot(
        db_path,
        project_id,
        "ARC",
        CDEState.WIP,
        path,
        "ARC.ifc",
        ProjectRole.ARC_LEAD.value,
    )
    conversation_id = storage.ensure_role_conversation(
        db_path,
        project_id,
        ProjectRole.ARC_LEAD,
    )
    selection = {
        "model_kind": "ARC",
        "cde_state": CDEState.WIP.value,
        "step_id": target.id(),
        "ifc_type": target.is_a(),
        "global_id": target.GlobalId,
        "name": target.Name,
    }
    storage.set_selection(
        db_path,
        project_id,
        Identity.ARC,
        "ARC",
        target.id(),
        target.is_a(),
        target.GlobalId,
        target.Name,
        CDEState.WIP,
    )
    return db_path, project_id, conversation_id, path, selection


def _by_global_id(model: ifcopenshell.file, global_id: str):
    matches = model.by_guid(global_id)
    return matches


def test_selected_delete_intent_is_narrow() -> None:
    assert is_selected_element_delete_request("删除这个构件")
    assert is_selected_element_delete_request("把它删了")
    assert is_selected_element_delete_request("Remove the selected element")
    assert not is_selected_element_delete_request("删除项目")
    assert not is_selected_element_delete_request("查看这个构件")


def test_selected_element_delete_is_atomic_and_updates_model_generation(
    tmp_path: Path,
) -> None:
    db_path, project_id, conversation_id, path, selection = (
        _project_with_furniture(tmp_path)
    )
    original = ifcopenshell.open(str(path))
    survivor = next(
        item for item in original.by_type("IfcFurnishingElement")
        if item.GlobalId != selection["global_id"]
    )
    survivor_global_id = survivor.GlobalId

    result = delete_selected_element(
        db_path,
        project_id,
        conversation_id,
        ProjectRole.ARC_LEAD,
        selection,
        "删除这个构件",
    )

    edited = ifcopenshell.open(str(path))
    assert result["status"] == "completed"
    assert result["product_count_before"] == 2
    assert result["product_count_after"] == 1
    assert result["other_products_unchanged"] is True
    with pytest.raises(RuntimeError):
        _by_global_id(edited, selection["global_id"])
    assert _by_global_id(edited, survivor_global_id).Name == "Chair 1"
    assert storage.get_model_slot(
        db_path, project_id, "ARC", CDEState.WIP
    )["generation"] == 2
    assert storage.get_task(db_path, result["task_id"])["status"] == "completed"
    assert storage.get_selection(db_path, project_id, Identity.ARC) is None
    events = storage.list_audit_events(db_path, project_id)
    assert any(
        event["operation"] == "ifcmcp_edit" and event["status"] == "completed"
        for event in events
    )


def test_selected_element_delete_rejects_stale_selection(tmp_path: Path) -> None:
    db_path, project_id, conversation_id, path, selection = (
        _project_with_furniture(tmp_path)
    )
    selection["name"] = "Wrong name"
    original = path.read_bytes()

    with pytest.raises(ValueError, match="no longer matches"):
        delete_selected_element(
            db_path,
            project_id,
            conversation_id,
            ProjectRole.ARC_LEAD,
            selection,
            "删除这个构件",
        )

    assert path.read_bytes() == original
    task = storage.list_tasks(db_path, project_id)[0]
    assert task["status"] == "failed"
