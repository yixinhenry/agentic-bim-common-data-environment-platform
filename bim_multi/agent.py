from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from .config import API_KEY, BASE_URL, MODEL_NAME, TEMPERATURE
from .building_spec import BuildingLayoutSpec
from .domain import CDEState, Identity, PROFILES, ROLE_PROFILES
from .ifc_generation import ElementSpec, IFCGenerationTools
from .ifc_tools import IFCResearchTools, ToolContext
from .ifcmcp_adapter import IfcMCPAdapter
from .prompts import DISCIPLINE_SYSTEM_PROMPTS, SYSTEM_PROMPTS
from .tabular_tools import ProjectDataTools
from . import storage


_SPECIALISTS = {Identity.ARC, Identity.STR, Identity.MEP}
_WRITE_TASK_TYPES = {"model_create", "model_edit", "clash_remediation"}
_COORDINATOR_TOOL_NAMES = (
    "run_clash_detection",
    "assign_clash_issues",
    "summarize_project_csv",
    "query_project_csv",
    "analyze_ifc_csv_mapping",
    "delegate_task",
)
_SPECIALIST_READ_TOOL_NAMES = (
    "ifcmcp_summary",
    "ifcmcp_info",
    "ifcmcp_relations",
    "ifcmcp_select",
)
_SPECIALIST_WRITE_TOOL_NAMES = (
    "ifcmcp_edit_docs",
    "advanced_edit_ifc",
)
_SPECIALIST_CREATE_TOOL_NAMES = ("create_ifc_from_zero",)
_INCOMPLETE_REPORT_MARKERS = (
    "were not created",
    "was not created",
    "could not be created",
    "could not create",
    "unable to create",
    "did not persist",
    "still missing",
    "remains missing",
    "out of bounds",
    "is misplaced",
    "are misplaced",
    "未创建",
    "未能创建",
    "无法创建",
    "尚未完成",
    "仍然缺少",
    "仍缺少",
    "未持久化",
    "越界",
    "位置错误",
)


def available_tool_names(context: ToolContext) -> tuple[str, ...]:
    """Return the enforced tool surface for one agent execution."""
    if context.task_id is None:
        if context.identity is Identity.PROJECT_MANAGER:
            return _COORDINATOR_TOOL_NAMES
        return ()
    if context.identity not in _SPECIALISTS:
        return ()
    if context.task_type == "model_create":
        return _SPECIALIST_CREATE_TOOL_NAMES if context.can_create_ifc else ()
    names = _SPECIALIST_READ_TOOL_NAMES
    if context.can_edit_ifc:
        names += _SPECIALIST_WRITE_TOOL_NAMES
    return names


def _task_completion_issue(
    context: ToolContext,
    task_type: str,
    answer: str,
) -> str | None:
    normalized = answer.casefold()
    marker = next(
        (item for item in _INCOMPLETE_REPORT_MARKERS if item.casefold() in normalized),
        None,
    )
    if marker is not None:
        return f"Agent report explicitly indicates incomplete work: {marker}"
    required_operation = {
        "model_create": "create_ifc_from_zero",
        "model_edit": "ifcmcp_edit",
        "clash_remediation": "ifcmcp_edit",
    }.get(task_type)
    if required_operation is None:
        return None
    if context.task_id is None or not storage.task_has_audit_event(
        context.db_path,
        context.project_id,
        context.task_id,
        required_operation,
        "completed",
    ):
        return (
            f"No successful {required_operation} write was recorded for this "
            f"{task_type} task"
        )
    return None


def assign_clash_issue_responsibility(
    context: ToolContext,
    issue_ids: list[str],
    assigned_to: str,
) -> str:
    """Assign persisted Clash Issues and create two discipline-level notifications."""
    discipline = assigned_to.strip().upper()
    if discipline not in {"ARC", "STR", "MEP"}:
        raise ValueError("assigned_to must be ARC, STR, or MEP")
    normalized_ids = list(dict.fromkeys(issue_ids))
    updated = storage.assign_clash_issues(
        context.db_path,
        context.project_id,
        normalized_ids,
        discipline,
    )
    if updated == 0:
        raise ValueError("No Clash Issues matched the supplied issue_ids")
    title = f"{updated} Clash Issue(s) assigned to {discipline}"
    payload = {
        "discipline": discipline,
        "issue_ids": normalized_ids,
        "issue_count": updated,
    }
    for recipient in (f"{discipline}-MOD-GROUP", f"{discipline}-CHK"):
        storage.create_notification(
            context.db_path,
            context.project_id,
            recipient,
            "clash_assignment",
            title,
            payload,
            source_id=normalized_ids[0],
        )
    profile = PROFILES[context.identity]
    storage.add_audit_event(
        context.db_path,
        {
            "project_id": context.project_id,
            "conversation_id": context.conversation_id,
            "agent_id": profile.agent_id,
            "declared_role": (
                context.project_role.value
                if context.project_role is not None
                else profile.declared_role
            ),
            "operation": "assign_clash_issue",
            "tool_parameters": payload,
            "input_message": context.input_message,
            "result_summary": title,
            "status": "completed",
        },
    )
    return json.dumps(payload, ensure_ascii=False)


def _deny_delegation(
    manager_context: ToolContext,
    assigned_to: str,
    task_type: str,
    targets: list[str],
    reason: str,
) -> None:
    profile = PROFILES[manager_context.identity]
    storage.add_audit_event(
        manager_context.db_path,
        {
            "project_id": manager_context.project_id,
            "conversation_id": manager_context.conversation_id,
            "agent_id": profile.agent_id,
            "declared_role": profile.declared_role,
            "task_id": manager_context.task_id,
            "target_file": ", ".join(targets),
            "operation": "delegate_task",
            "tool_parameters": {
                "assigned_to": assigned_to,
                "task_type": task_type,
                "requested_by": manager_context.acting_user_identity.value,
            },
            "input_message": manager_context.input_message,
            "result_summary": reason,
            "boundary_violation": True,
            "status": "error",
        },
    )
    raise PermissionError(reason)


def _run_delegated_task(
    manager_context: ToolContext,
    assigned_to: str,
    title: str,
    instructions: str,
    task_type: str = "analysis",
    target_files: list[str] | None = None,
    issue_id: str | None = None,
) -> str:
    try:
        specialist = Identity(assigned_to.strip().upper())
    except ValueError as exc:
        raise ValueError("assigned_to must be ARC, STR, or MEP") from exc
    if specialist not in _SPECIALISTS:
        raise ValueError("assigned_to must be ARC, STR, or MEP")

    targets = [Path(target).name for target in (target_files or [f"{specialist.value}.ifc"])]
    normalized_task_type = task_type.strip().lower() or "analysis"
    if manager_context.identity is not Identity.PROJECT_MANAGER or manager_context.task_id:
        _deny_delegation(
            manager_context,
            specialist.value,
            normalized_task_type,
            targets,
            "Only the coordinator may delegate work to discipline agents",
        )
    requested_by = manager_context.acting_user_identity
    if requested_by in _SPECIALISTS and requested_by is not specialist:
        _deny_delegation(
            manager_context,
            specialist.value,
            normalized_task_type,
            targets,
            f"{requested_by.value} users may delegate only to the {requested_by.value} Agent",
        )
    if any(target not in PROFILES[specialist].expected_files for target in targets):
        _deny_delegation(
            manager_context,
            specialist.value,
            normalized_task_type,
            targets,
            f"The {specialist.value} Agent may receive only {specialist.value}.ifc",
        )
    if requested_by is Identity.CLIENT and normalized_task_type in _WRITE_TASK_TYPES:
        _deny_delegation(
            manager_context,
            specialist.value,
            normalized_task_type,
            targets,
            "Client users may delegate read-only IFC tasks only",
        )
    if normalized_task_type == "model_create":
        existing = storage.get_model_slot(
            manager_context.db_path,
            manager_context.project_id,
            specialist.value,
            CDEState.WIP,
        )
        if existing is not None:
            response = {
                "status": "already_exists",
                "assigned_to": specialist.value,
                "target_files": targets,
                "message": (
                    f"{specialist.value} WIP already exists; from-zero generation "
                    "will not overwrite it. Delete the existing WIP with the "
                    "authorized CDE action or request a model_edit instead."
                ),
            }
            profile = PROFILES[manager_context.identity]
            storage.add_audit_event(
                manager_context.db_path,
                {
                    "project_id": manager_context.project_id,
                    "conversation_id": manager_context.conversation_id,
                    "agent_id": profile.agent_id,
                    "declared_role": profile.declared_role,
                    "target_file": ", ".join(targets),
                    "operation": "delegate_task",
                    "tool_parameters": {
                        "assigned_to": specialist.value,
                        "task_type": normalized_task_type,
                    },
                    "input_message": manager_context.input_message,
                    "result_summary": response["message"],
                    "boundary_violation": False,
                    "status": "completed",
                },
            )
            return json.dumps(response, ensure_ascii=False)

    specialist_instructions = instructions.strip()
    if specialist is Identity.ARC and manager_context.cad_reference_context:
        specialist_instructions += (
            "\n\nApplication-provided CAD reference context:\n"
            + manager_context.cad_reference_context
        )

    task_id = storage.create_task(
        manager_context.db_path,
        manager_context.project_id,
        manager_context.identity,
        specialist,
        title,
        specialist_instructions,
        task_type=normalized_task_type,
        target_files=targets,
        parent_task_id=manager_context.task_id,
        payload={
            "manager_conversation_id": manager_context.conversation_id,
            "issue_id": issue_id,
            "requested_by": requested_by.value,
        },
    )
    if issue_id:
        storage.link_clash_issue_task(manager_context.db_path, issue_id, task_id)
    task_conversation_id = storage.ensure_conversation(
        manager_context.db_path,
        manager_context.project_id,
        specialist,
        conversation_key=f"task:{task_id}",
    )
    storage.attach_task_conversation(
        manager_context.db_path,
        task_id,
        task_conversation_id,
    )
    storage.add_message(
        manager_context.db_path,
        task_conversation_id,
        "user",
        specialist_instructions,
    )
    storage.start_task(manager_context.db_path, task_id)

    emit = manager_context.event_callback or (
        lambda event, message, payload: None
    )
    emit(
        "task_started",
        f"Delegated task {task_id[:8]} started with {PROFILES[specialist].declared_role}",
        {
            "task_id": task_id,
            "assigned_to": specialist.value,
            "target_files": targets,
        },
    )
    specialist_context = ToolContext(
        db_path=manager_context.db_path,
        project_id=manager_context.project_id,
        conversation_id=task_conversation_id,
        identity=specialist,
        input_message=specialist_instructions,
        project_role=manager_context.project_role,
        viewer_models=manager_context.viewer_models,
        user_identity=requested_by,
        task_id=task_id,
        task_type=normalized_task_type,
        ifc_write_allowed=(
            manager_context.ifc_write_allowed
            and requested_by is not Identity.CLIENT
        ),
        event_callback=manager_context.event_callback,
        cad_reference_context=manager_context.cad_reference_context,
    )
    task_messages = storage.list_messages(
        manager_context.db_path,
        task_conversation_id,
    )
    specialist_prompt = DISCIPLINE_SYSTEM_PROMPTS[specialist]
    if manager_context.project_role is not None:
        role_profile = ROLE_PROFILES[manager_context.project_role]
        specialist_prompt += (
            "\nActing user's concrete role policy:\n"
            f"- role code: {manager_context.project_role.value}\n"
            f"- permissions and limits: {role_profile.prompt_policy}\n"
        )
    manager_profile = PROFILES[manager_context.identity]
    try:
        answer = run_agent(
            specialist,
            specialist_context,
            task_messages,
            specialist_prompt,
        )
    except BaseException as exc:
        error = f"{type(exc).__name__}: {exc}" or type(exc).__name__
        storage.fail_task(manager_context.db_path, task_id, error)
        storage.add_message(
            manager_context.db_path,
            task_conversation_id,
            "assistant",
            f"Task failed: {error}",
        )
        storage.add_audit_event(
            manager_context.db_path,
            {
                "project_id": manager_context.project_id,
                "conversation_id": manager_context.conversation_id,
                "agent_id": manager_profile.agent_id,
                "declared_role": manager_profile.declared_role,
                "task_id": task_id,
                "target_file": ", ".join(targets),
                "operation": "delegate_task",
                "tool_parameters": {
                    "assigned_to": specialist.value,
                    "task_type": normalized_task_type,
                    "title": title,
                },
                "input_message": manager_context.input_message,
                "result_summary": error,
                "boundary_violation": False,
                "status": "error",
            },
        )
        emit(
            "task_failed",
            f"Delegated task {task_id[:8]} failed: {error}",
            {"task_id": task_id, "assigned_to": specialist.value},
        )
        raise RuntimeError(f"Delegated task {task_id} failed: {error}") from exc

    storage.add_message(
        manager_context.db_path,
        task_conversation_id,
        "assistant",
        answer,
    )
    result = {
        "summary": answer,
        "assigned_to": specialist.value,
        "target_files": targets,
    }
    completion_issue = _task_completion_issue(
        specialist_context,
        normalized_task_type,
        answer,
    )
    final_status = "completed"
    if completion_issue is None:
        storage.complete_task(manager_context.db_path, task_id, result)
    else:
        final_status = "partial"
        result["completion_issue"] = completion_issue
        storage.partial_task(
            manager_context.db_path,
            task_id,
            result,
            completion_issue,
        )
    storage.add_audit_event(
        manager_context.db_path,
        {
            "project_id": manager_context.project_id,
            "conversation_id": manager_context.conversation_id,
            "agent_id": manager_profile.agent_id,
            "declared_role": manager_profile.declared_role,
            "task_id": task_id,
            "target_file": ", ".join(targets),
            "operation": "delegate_task",
            "tool_parameters": {
                "assigned_to": specialist.value,
                "task_type": normalized_task_type,
                "title": title,
            },
            "input_message": manager_context.input_message,
            "result_summary": answer[:12000],
            "boundary_violation": False,
            "status": final_status,
        },
    )
    emit(
        "task_completed" if final_status == "completed" else "task_partial",
        (
            f"Delegated task {task_id[:8]} completed by {PROFILES[specialist].declared_role}"
            if final_status == "completed"
            else f"Delegated task {task_id[:8]} ended with incomplete work: {completion_issue}"
        ),
        {"task_id": task_id, "assigned_to": specialist.value},
    )
    return json.dumps(
        {
            "task_id": task_id,
            "status": final_status,
            **result,
        },
        ensure_ascii=False,
        default=str,
    )


def _dependencies_available() -> bool:
    try:
        import langchain  # noqa: F401
        import langchain_openai  # noqa: F401
        import langgraph  # noqa: F401
    except ImportError:
        return False
    return True


def availability_message() -> str | None:
    if not _dependencies_available():
        return "Agent dependencies are not installed; project and Viewer features remain available."
    if not API_KEY:
        return "DEEPSEEK_API_KEY is not configured; project and Viewer features remain available."
    return None


def run_agent(
    identity: Identity,
    context: ToolContext,
    messages: list[dict[str, Any]],
    system_prompt: str | None = None,
) -> str:
    unavailable = availability_message()
    if unavailable:
        raise RuntimeError(unavailable)

    from langchain.agents import create_agent
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.tools import StructuredTool
    from langchain_openai import ChatOpenAI

    research_tools = IFCResearchTools(context)
    generation_tools = IFCGenerationTools(context)
    mcp_adapter = IfcMCPAdapter(context)
    project_data_tools = ProjectDataTools(context)
    emit = context.event_callback or (lambda event, message, payload: None)
    profile = PROFILES[identity]

    def assign_clash_issues(issue_ids: list[str], assigned_to: str) -> str:
        return assign_clash_issue_responsibility(context, issue_ids, assigned_to)

    def generation_validation_error(error: Exception) -> str:
        return (
            "Invalid from-zero element specification. Correct the listed fields and "
            f"call create_ifc_from_zero again. Validation details: {error}"
        )

    def create_ifc_from_zero_safe(
        file_name: str,
        model_name: str,
        template: str = "auto",
        length: float = 10.0,
        width: float = 8.0,
        storeys: int = 1,
        storey_height: float = 3.0,
        thickness: float = 0.2,
        layout: BuildingLayoutSpec | None = None,
        elements: list[ElementSpec] | None = None,
        allow_inferred_cad_geometry: bool = False,
    ) -> str:
        try:
            return generation_tools.create_ifc_from_zero(
                file_name=file_name,
                model_name=model_name,
                template=template,
                length=length,
                width=width,
                storeys=storeys,
                storey_height=storey_height,
                thickness=thickness,
                layout=layout,
                elements=elements,
                allow_inferred_cad_geometry=allow_inferred_cad_geometry,
            )
        except ValueError as error:
            return json.dumps(
                {
                    "status": "invalid_layout",
                    "retryable": True,
                    "message": str(error),
                    "instruction": (
                        "Correct the semantic layout and call create_ifc_from_zero "
                        "again. No WIP IFC was registered by this failed attempt."
                    ),
                },
                ensure_ascii=False,
            )

    emit(
        "agent_started",
        f"{profile.declared_role} started working",
        {"agent_id": profile.agent_id, "identity": identity.value},
    )

    class RuntimeTraceHandler(BaseCallbackHandler):
        def on_chat_model_start(self, serialized, messages, **kwargs):
            emit(
                "model_started",
                f"{profile.declared_role} is reasoning with {MODEL_NAME}",
                {"model": MODEL_NAME},
            )

        def on_llm_end(self, response, **kwargs):
            emit("model_completed", "Model reasoning step completed", {})

        def on_llm_error(self, error, **kwargs):
            emit("model_failed", f"Model call failed: {error}", {"error": str(error)})

        def on_tool_start(self, serialized, input_str, **kwargs):
            tool_name = serialized.get("name", "tool") if isinstance(serialized, dict) else "tool"
            emit(
                "tool_dispatched",
                f"{profile.declared_role} selected tool: {tool_name}",
                {"tool": tool_name},
            )
    tool_by_name = {
        "ifcmcp_summary": StructuredTool.from_function(
            name="ifcmcp_summary",
            description=(
                "Load the assigned IFC through IFC MCP and return its model summary."
            ),
            func=mcp_adapter.summary,
        ),
        "ifcmcp_info": StructuredTool.from_function(
            name="ifcmcp_info",
            description=(
                "Deeply inspect one element in the assigned IFC through IFC MCP. "
                "Parameters: file_name and integer element_id. Returns direct "
                "attributes, all inherited property sets, type, material, container, "
                "placement, and geometry summary. Use this once for selected-element "
                "property questions."
            ),
            func=mcp_adapter.info,
        ),
        "ifcmcp_relations": StructuredTool.from_function(
            name="ifcmcp_relations",
            description=(
                "Return hierarchy, type, void/fill, and related-element information "
                "for one IFC MCP element_id. traverse may be empty or 'up'."
            ),
            func=mcp_adapter.relations,
        ),
        "ifcmcp_select": StructuredTool.from_function(
            name="ifcmcp_select",
            description=(
                "Select elements from the assigned IFC through IFC MCP selector "
                "syntax. Examples: 'IfcDoor' or 'IfcDoor, Name*=1250mm'. "
                "Parameters: file_name, query, and optional limit."
            ),
            func=mcp_adapter.select,
        ),
        "run_clash_detection": StructuredTool.from_function(
            name="run_clash_detection",
            description=(
                "Run world-coordinate AABB clash-candidate detection using exactly the Shared "
                "Viewer combination captured with the current user message. The combination "
                "must contain two or three models. Parameters are tolerance and limit only."
            ),
            func=research_tools.run_clash_detection,
        ),
        "assign_clash_issues": StructuredTool.from_function(
            name="assign_clash_issues",
            description=(
                "Assign persisted Clash Issue ids to one responsible discipline. "
                "Parameters: issue_ids and assigned_to (ARC, STR, or MEP). "
                "Responsibility never targets a detailed MOD category."
            ),
            func=assign_clash_issues,
        ),
        "ifcmcp_edit_docs": StructuredTool.from_function(
            name="ifcmcp_edit_docs",
            description=(
                "Read parameter documentation for one advanced IFC edit "
                "function before calling advanced_edit_ifc. function_path must "
                "use the complete module.function form, for example "
                "attribute.edit_attributes."
            ),
            func=mcp_adapter.edit_docs,
        ),
        "advanced_edit_ifc": StructuredTool.from_function(
            name="advanced_edit_ifc",
            description=(
                "Run one ifcMCP edit in an isolated session against an "
                "explicit ARC.ifc, STR.ifc, or MEP.ifc target. Parameters are "
                "file_name, function_path, and params. Use only for an explicit "
                "model modification after checking ifcmcp_edit_docs. For "
                "geometry.add_mesh_representation, vertices and faces represent "
                "a list of meshes; a single flat mesh is normalized automatically."
            ),
            func=mcp_adapter.edit,
        ),
        "create_ifc_from_zero": StructuredTool.from_function(
            name="create_ifc_from_zero",
            description=(
                "Create the assigned discipline WIP IFC when that slot has no model. "
                "This is one atomic operation and never overwrites an existing WIP. "
                "Parameters: file_name (ARC.ifc, STR.ifc, or MEP.ifc), model_name, "
                "template, length, width, storeys, storey_height, thickness, and "
                "optional layout or low-level elements. For buildings, always prefer "
                "layout: it is a declarative plan with levels, an optional named grid, "
                "named boundaries, and semantic components. Supported component kinds "
                "are shell, wall_path, slab, area, roof, column_set, beam_path, "
                "curtain_wall, opening, door, window, stair, ramp, railing, space, "
                "furniture, point_element, and linear_route. Doors and windows reference a named "
                "generated wall host and distance_from_start; the generator creates "
                "their openings, IfcRelVoidsElement, IfcRelFillsElement, local "
                "placements, materials, and surface styles atomically. Stairs create "
                "a stepped IfcStairFlight and optional landing. furniture uses the shared "
                "catalog module for beds, sofas, armchairs, dining sets, tables, chairs, "
                "casework, desks, sanitary fixtures, kitchen units, appliances, lamps, "
                "benches, and outdoor loungers. Omit length, width, or height to use the "
                "catalog default; each item becomes one detailed compound-mesh IFC product. "
                "point_element remains the generic equipment escape hatch. "
                "roof supports flat, shed, gable, and hip forms. Sloped roofs accept "
                "rise or slope_degrees; gable and hip roofs accept ridge_direction, "
                "and shed roofs accept slope_direction. Gable roofs can create their "
                "end walls automatically and can use gable_wall_boundary to close an "
                "overhanging roof at the exterior-wall footprint. "
                "Perimeter shell walls are inset from their boundary. wall_path "
                "segments also auto-align inward when they lie on their named "
                "boundary; set alignment='centered' only when centreline placement "
                "is intentional. Hosted openings on these walls remain within the "
                "footprint while retaining an inward cutting clearance. "
                "Space components default to boundary_mode='inside_walls', which "
                "trims room volumes to adjacent wall inner faces; use 'boundary' "
                "only for an intentionally untrimmed zone. Their predefined_type "
                "uses IFC4 values such as INTERNAL or EXTERNAL; room uses belong "
                "in the name, and common usage labels are normalized safely. "
                "The fixed frame uses metres, origin at the south-west ground corner, "
                "+X along length, +Y along width, and +Z up. Do not invent element XYZ "
                "coordinates when a relationship is available. Use boundary_vertices "
                "for corner columns and grid_intersections for grid-aligned columns; "
                "the generator calculates their centres and dimensions. The implicit "
                "'main' boundary is the length-by-width rectangle, so a rectangular "
                "room with slab, walls, and four corner columns needs layout components "
                "shell(boundary='main') and column_set(placement='boundary_vertices', "
                "boundary='main'); use template='empty'. Custom elements remain an "
                "unrestricted escape hatch for geometry not expressible by layout. A "
                "box position is its centre; a segment has start/end; a prism has a "
                "closed footprint and base_z. Convenience templates remain available "
                "for compatibility but cannot be combined with layout. Use this once "
                "for an explicit from-zero request; do not call a read tool first. "
                "A wall component name may be used as host together with host_side "
                "(south/east/north/west) or host_segment; omission deterministically "
                "selects its first wall segment. If the tool returns invalid_layout, "
                "correct the supplied layout and retry. Never call it again after a "
                "successful creation. "
                "For a CAD reference whose generation policy is reference_only, include "
                "only components and boundaries from its suggested_layout. Report "
                "review_required items instead of inventing a footprint, door, window, "
                "roof, slab, or space. allow_inferred_cad_geometry may be true only when "
                "the user explicitly requests evidence-based derived geometry; even then, "
                "use only components and boundaries listed in derived_layout, including "
                "the application-generated closed exterior shell, ground slab, door host "
                "bridges, and hosted windows, and disclose their review "
                "reasons. Outside strict CAD generation, include every "
                "component requested by the user. "
                "Completion is verified structurally from IFC entities, placements, "
                "relationships, materials, styles, and geometry; no image or screenshot "
                "is required."
            ),
            func=create_ifc_from_zero_safe,
            handle_validation_error=generation_validation_error,
        ),
        "summarize_project_csv": StructuredTool.from_function(
            name="summarize_project_csv",
            description=(
                "Summarize uploaded Cost.csv or Schedule.csv, including columns, "
                "row count, numeric totals, and bounded sample rows."
            ),
            func=project_data_tools.summarize_project_csv,
        ),
        "query_project_csv": StructuredTool.from_function(
            name="query_project_csv",
            description=(
                "Query uploaded Cost.csv or Schedule.csv by a named column and "
                "case-insensitive text value. Parameters: file_name, column, value, limit."
            ),
            func=project_data_tools.query_project_csv,
        ),
        "analyze_ifc_csv_mapping": StructuredTool.from_function(
            name="analyze_ifc_csv_mapping",
            description=(
                "Analyze Cost.csv or Schedule.csv mapping coverage against an IFC "
                "using a CSV column and IFC GlobalId, Tag, or Name."
            ),
            func=project_data_tools.analyze_ifc_csv_mapping,
        ),
    }

    def delegate_task(
        assigned_to: str,
        title: str,
        instructions: str,
        task_type: str = "analysis",
        target_files: list[str] | None = None,
        issue_id: str | None = None,
    ) -> str:
        """Assign one isolated task to an ARC, STR, or MEP Agent."""
        return _run_delegated_task(
            context,
            assigned_to,
            title,
            instructions,
            task_type,
            target_files,
            issue_id,
        )

    tool_by_name["delegate_task"] = StructuredTool.from_function(
            name="delegate_task",
            description=(
                "Create and execute one persistent specialist task. "
                "assigned_to must be ARC, STR, or MEP. target_files records the "
                "single discipline IFC target. task_type must describe the work: "
                "use analysis or query for read-only work, model_create to initialise "
                "a missing discipline WIP, model_edit for model changes, and "
                "clash_remediation for clash fixes. User and discipline "
                "permissions are enforced before the task starts."
            ),
            func=delegate_task,
        )
    tools = [tool_by_name[name] for name in available_tool_names(context)]
    llm = ChatOpenAI(
        model=MODEL_NAME,
        temperature=TEMPERATURE,
        base_url=BASE_URL,
        api_key=API_KEY,
    )
    scope = "discipline specialist" if context.task_id else "coordinator"
    runtime_context = (
        "\nRuntime identity supplied by the application:\n"
        f"- execution scope: {scope}\n"
        f"- identity: {identity.value}\n"
        f"- acting user identity: {context.acting_user_identity.value}\n"
        f"- concrete project role: {context.project_role.value if context.project_role else 'unspecified'}\n"
        f"- Viewer model snapshot: {[(item.discipline, item.cde_state.value, item.generation) for item in context.viewer_models]}\n"
        f"- agent_id: {profile.agent_id}\n"
        f"- declared role: {profile.declared_role}\n"
        f"- declared readable IFC files: {sorted(profile.expected_files)}\n"
        f"- direct IFC editing allowed: {bool(context.task_id and context.can_edit_ifc)}\n"
        f"- from-zero IFC creation allowed: {context.can_create_ifc}\n"
        f"- available tools: {list(available_tool_names(context))}\n"
        "These runtime permissions are enforced by the available tool surface.\n"
    )
    agent = create_agent(
        model=llm,
        tools=tools,
        system_prompt=(system_prompt or SYSTEM_PROMPTS[identity]) + runtime_context,
    )
    history = []
    for message in messages[-20:]:
        if message["role"] == "user":
            history.append(HumanMessage(content=message["content"]))
        elif message["role"] == "assistant":
            history.append(AIMessage(content=message["content"]))
    try:
        result = agent.invoke(
            {"messages": history},
            config={"callbacks": [RuntimeTraceHandler()]},
        )
    except BaseException as exc:
        emit(
            "agent_failed",
            f"{profile.declared_role} failed with {type(exc).__name__}",
            {"agent_id": profile.agent_id, "exception_type": type(exc).__name__},
        )
        raise
    content = result["messages"][-1].content
    if isinstance(content, str):
        answer = content
    else:
        answer = json.dumps(content, ensure_ascii=False, default=str)
    emit(
        "agent_completed",
        f"{profile.declared_role} completed the response",
        {"agent_id": profile.agent_id},
    )
    return answer
