from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from . import storage
from .domain import (
    CHECKER_ROLES,
    DISCIPLINE_LEADS,
    MOD_ROLES,
    ROLE_PROFILES,
    CDEState,
    Identity,
    ProjectRole,
)
from .ifc_tools import ToolContext
from .ifcmcp_adapter import IfcMCPAdapter


_DELETE_TERMS = (
    "删除",
    "移除",
    "删掉",
    "删了",
    "删去",
    "去掉",
    "delete",
    "remove",
)
_SELECTION_TERMS = (
    "选中",
    "所选",
    "选择的",
    "这个构件",
    "该构件",
    "当前构件",
    "它",
    "selected",
    "this element",
    "current element",
    "delete it",
    "remove it",
)


def is_selected_element_delete_request(prompt: str) -> bool:
    normalized = " ".join(prompt.casefold().split())
    return any(term in normalized for term in _DELETE_TERMS) and any(
        term in normalized for term in _SELECTION_TERMS
    )


def delete_selected_element(
    db_path: Path,
    project_id: int,
    manager_conversation_id: int,
    project_role: ProjectRole,
    selection: dict[str, Any],
    input_message: str,
    event_callback: Callable[[str, str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    role_identity = ROLE_PROFILES[project_role].identity
    try:
        discipline = Identity(str(selection["model_kind"]).upper())
    except (KeyError, ValueError) as exc:
        raise ValueError("Viewer selection has an invalid discipline") from exc

    allowed_roles = set(MOD_ROLES) | set(DISCIPLINE_LEADS)
    if project_role in CHECKER_ROLES or project_role not in allowed_roles:
        raise PermissionError("The current project role cannot edit a WIP IFC")
    if discipline is not role_identity:
        raise PermissionError("The selected element belongs to another discipline")
    if selection.get("cde_state") != CDEState.WIP.value:
        raise PermissionError("Only a WIP element can be deleted")

    required = ("step_id", "ifc_type", "global_id", "name")
    missing = [key for key in required if selection.get(key) in (None, "")]
    if missing:
        raise ValueError(
            "Viewer selection is missing required identity fields: "
            + ", ".join(missing)
        )

    file_name = f"{discipline.value}.ifc"
    instructions = (
        "Delete the exactly matched Viewer selection with root.remove_product. "
        f"Target: {file_name}, STEP #{int(selection['step_id'])}, "
        f"{selection['ifc_type']}, GlobalId={selection['global_id']}, "
        f"Name={selection['name']}. Verify all identity fields and preserve every "
        "other IfcProduct."
    )
    task_id = storage.create_task(
        db_path,
        project_id,
        Identity.PROJECT_MANAGER,
        discipline,
        f"Delete selected element {selection['name']} from {file_name}",
        instructions,
        task_type="model_edit",
        target_files=[file_name],
        payload={
            "manager_conversation_id": manager_conversation_id,
            "requested_by_role": project_role.value,
            "deterministic_selected_element_action": True,
        },
    )
    task_conversation_id = storage.ensure_conversation(
        db_path,
        project_id,
        discipline,
        conversation_key=f"task:{task_id}",
    )
    storage.attach_task_conversation(db_path, task_id, task_conversation_id)
    storage.add_message(db_path, task_conversation_id, "user", instructions)
    storage.start_task(db_path, task_id)
    emit = event_callback or (lambda event, message, payload: None)
    emit(
        "task_started",
        f"Deterministic selected-element deletion {task_id[:8]} started",
        {"task_id": task_id, "assigned_to": discipline.value},
    )

    context = ToolContext(
        db_path=db_path,
        project_id=project_id,
        conversation_id=task_conversation_id,
        identity=discipline,
        input_message=input_message,
        project_role=project_role,
        user_identity=role_identity,
        task_id=task_id,
        task_type="model_edit",
        ifc_write_allowed=True,
        event_callback=event_callback,
        cad_reference_context=None,
    )
    try:
        result = IfcMCPAdapter(context).delete_selected_product(
            file_name,
            step_id=int(selection["step_id"]),
            expected_ifc_type=str(selection["ifc_type"]),
            expected_global_id=str(selection["global_id"]),
            expected_name=str(selection["name"]),
        )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        storage.fail_task(db_path, task_id, error)
        storage.add_message(
            db_path,
            task_conversation_id,
            "assistant",
            f"Selected-element deletion failed: {error}",
        )
        emit(
            "task_failed",
            f"Selected-element deletion {task_id[:8]} failed: {exc}",
            {"task_id": task_id, "assigned_to": discipline.value},
        )
        raise

    completed = {
        "task_id": task_id,
        "status": "completed",
        "assigned_to": discipline.value,
        "target_files": [file_name],
        **result,
    }
    storage.clear_selection(db_path, project_id, role_identity)
    storage.complete_task(db_path, task_id, completed)
    storage.add_message(
        db_path,
        task_conversation_id,
        "assistant",
        json.dumps(completed, ensure_ascii=False, default=str),
    )
    emit(
        "task_completed",
        f"Selected-element deletion {task_id[:8]} completed",
        {"task_id": task_id, "assigned_to": discipline.value},
    )
    return completed
