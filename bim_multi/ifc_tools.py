from __future__ import annotations

import gc
import heapq
import json
import multiprocessing
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import projects, storage
from .domain import (
    CDEState,
    Identity,
    PROFILES,
    ProjectRole,
    expected_access,
    role_discipline,
)


CLASH_GEOMETRY_WORKERS = 1
CLASH_GEOMETRY_BATCH_SIZE = 250


@dataclass(frozen=True)
class ViewerModelSnapshot:
    discipline: str
    cde_state: CDEState
    updated_at: str
    generation: int
    size: int


@dataclass(frozen=True)
class ToolContext:
    db_path: Path
    project_id: int
    conversation_id: int
    identity: Identity
    input_message: str
    project_role: ProjectRole | None = None
    viewer_models: tuple[ViewerModelSnapshot, ...] = ()
    user_identity: Identity | None = None
    task_id: str | None = None
    task_type: str | None = None
    ifc_write_allowed: bool = True
    event_callback: Callable[[str, str, dict[str, Any]], None] | None = None
    cad_reference_context: str | None = None

    @property
    def acting_user_identity(self) -> Identity:
        """Return the user whose permissions govern this agent execution."""
        return self.user_identity or self.identity

    @property
    def can_edit_ifc(self) -> bool:
        return (
            self.ifc_write_allowed
            and self.acting_user_identity is not Identity.CLIENT
        )

    @property
    def can_create_ifc(self) -> bool:
        """Allow every discipline member to initialise its team's missing WIP."""
        return (
            self.task_id is not None
            and self.task_type == "model_create"
            and self.project_role is not None
            and self.identity in {Identity.ARC, Identity.STR, Identity.MEP}
            and self.acting_user_identity is self.identity
            and role_discipline(self.project_role) == self.identity.value
        )


def _vertex_bounds(vertices) -> tuple[float, float, float, float, float, float] | None:
    if len(vertices) < 3:
        return None
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for index in range(0, len(vertices) - 2, 3):
        x, y, z = vertices[index], vertices[index + 1], vertices[index + 2]
        min_x, min_y, min_z = min(min_x, x), min(min_y, y), min(min_z, z)
        max_x, max_y, max_z = max(max_x, x), max(max_y, y), max(max_z, z)
    return min_x, min_y, min_z, max_x, max_y, max_z


def _aabb_overlap(bounds_a, bounds_b, tolerance: float) -> bool:
    return all(
        min(bounds_a[axis + 3], bounds_b[axis + 3])
        - max(bounds_a[axis], bounds_b[axis])
        > tolerance
        for axis in range(3)
    )


def _sweep_axis(boxes_a, boxes_b) -> int:
    if not boxes_a and not boxes_b:
        return 0
    spans = []
    for axis in range(3):
        minimum = min(
            box[0][axis] for boxes in (boxes_a, boxes_b) for box in boxes
        )
        maximum = max(
            box[0][axis + 3]
            for boxes in (boxes_a, boxes_b)
            for box in boxes
        )
        spans.append(maximum - minimum)
    return max(range(3), key=spans.__getitem__)


def _sweep_pair(
    kind_a: str,
    boxes_a: list[tuple[tuple[float, ...], dict[str, Any]]],
    kind_b: str,
    boxes_b: list[tuple[tuple[float, ...], dict[str, Any]]],
    tolerance: float,
    limit: int,
    progress: Callable[[str, dict[str, Any]], None],
) -> tuple[list[dict[str, Any]], bool]:
    """Return bounded cross-model AABB overlaps using one-axis sweep-and-prune."""
    if not boxes_a or not boxes_b:
        return [], False
    axis = _sweep_axis(boxes_a, boxes_b)
    scan_kind, scan_boxes = kind_a, boxes_a
    indexed_kind, indexed_boxes = kind_b, boxes_b
    if len(indexed_boxes) > len(scan_boxes):
        scan_kind, indexed_kind = indexed_kind, scan_kind
        scan_boxes, indexed_boxes = indexed_boxes, scan_boxes
    scan_boxes = sorted(scan_boxes, key=lambda box: box[0][axis])
    indexed_boxes = sorted(indexed_boxes, key=lambda box: box[0][axis])
    active: dict[int, tuple[tuple[float, ...], dict[str, Any]]] = {}
    expiry: list[tuple[float, int]] = []
    indexed_position = 0
    results: list[dict[str, Any]] = []
    reported = 0
    total = len(scan_boxes)

    for position, scan_box in enumerate(scan_boxes, start=1):
        scan_bounds, scan_element = scan_box
        scan_min = scan_bounds[axis]
        scan_max = scan_bounds[axis + 3]
        while (
            indexed_position < len(indexed_boxes)
            and indexed_boxes[indexed_position][0][axis] < scan_max - tolerance
        ):
            indexed_box = indexed_boxes[indexed_position]
            active[indexed_position] = indexed_box
            heapq.heappush(
                expiry,
                (indexed_box[0][axis + 3], indexed_position),
            )
            indexed_position += 1
        while expiry and expiry[0][0] <= scan_min + tolerance:
            _, expired = heapq.heappop(expiry)
            active.pop(expired, None)

        for indexed_bounds, indexed_element in active.values():
            if not _aabb_overlap(scan_bounds, indexed_bounds, tolerance):
                continue
            element_a, element_b = (
                (scan_element, indexed_element)
                if scan_kind == kind_a
                else (indexed_element, scan_element)
            )
            results.append(
                {
                    "pair": f"{kind_a}-{kind_b}",
                    "a": element_a,
                    "b": element_b,
                    "distance": 0.0,
                    "method": "AABB-SAP",
                }
            )
            if len(results) >= limit:
                return results, True

        milestone = min(10, position * 10 // total)
        if milestone > reported:
            reported = milestone
            progress(
                f"Comparing {kind_a}-{kind_b}: {milestone * 10}%",
                {
                    "stage": "comparison",
                    "pair": f"{kind_a}-{kind_b}",
                    "percent": milestone * 10,
                },
            )
    return results, False


def _geometry_boxes(
    kind: str,
    path: str,
    progress: Callable[[str, dict[str, Any]], None],
) -> list[tuple[tuple[float, ...], dict[str, Any]]]:
    import ifcopenshell
    import ifcopenshell.geom

    progress(
        f"Generating {kind} geometry",
        {"stage": "geometry", "discipline": kind, "percent": 0},
    )
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    model = ifcopenshell.open(path)
    products = [
        entity
        for entity in model.by_type("IfcProduct")
        if getattr(entity, "Representation", None) is not None
        and getattr(entity, "GlobalId", None)
        and not entity.is_a("IfcSpace")
    ]
    boxes = []
    processed = 0
    reported = 0
    total = max(1, len(products))
    for offset in range(0, len(products), CLASH_GEOMETRY_BATCH_SIZE):
        batch = products[offset : offset + CLASH_GEOMETRY_BATCH_SIZE]
        iterator = ifcopenshell.geom.iterator(
            settings,
            model,
            min(CLASH_GEOMETRY_WORKERS, max(1, os.cpu_count() or 1)),
            include=batch,
        )
        if iterator.initialize():
            while True:
                shape = iterator.get()
                bounds = _vertex_bounds(shape.geometry.verts)
                entity = model.by_guid(shape.guid)
                if bounds is not None and entity is not None:
                    boxes.append(
                        (
                            bounds,
                            {
                                "step_id": entity.id(),
                                "ifc_type": entity.is_a(),
                                "global_id": entity.GlobalId,
                                "name": getattr(entity, "Name", None),
                            },
                        )
                    )
                processed += 1
                milestone = min(10, processed * 10 // total)
                if milestone > reported:
                    reported = milestone
                    progress(
                        f"Generating {kind} geometry: {milestone * 10}%",
                        {
                            "stage": "geometry",
                            "discipline": kind,
                            "percent": milestone * 10,
                        },
                    )
                if not iterator.next():
                    break
        del iterator, batch
        gc.collect()
    progress(
        f"{kind} geometry ready: {len(boxes)} element boxes",
        {
            "stage": "geometry",
            "discipline": kind,
            "percent": 100,
            "box_count": len(boxes),
        },
    )
    del products, model
    gc.collect()
    return boxes


def _compute_clashes(
    resolved: list[tuple[str, str]],
    tolerance: float,
    limit: int,
    progress: Callable[[str, dict[str, Any]], None],
) -> dict[str, Any]:
    model_data = [
        (kind, _geometry_boxes(kind, path, progress)) for kind, path in resolved
    ]
    results = []
    pair_counts = {}
    pair_truncated = {}
    for index, (kind_a, boxes_a) in enumerate(model_data):
        for kind_b, boxes_b in model_data[index + 1 :]:
            pair = f"{kind_a}-{kind_b}"
            progress(
                f"Comparing {pair} with Sweep-and-Prune",
                {"stage": "comparison", "pair": pair, "percent": 0},
            )
            pair_results, truncated = _sweep_pair(
                kind_a,
                boxes_a,
                kind_b,
                boxes_b,
                tolerance,
                limit,
                progress,
            )
            results.extend(pair_results)
            pair_counts[pair] = len(pair_results)
            pair_truncated[pair] = truncated
            progress(
                f"{pair} comparison complete: {len(pair_results)} clash(es)"
                + (" (limit reached)" if truncated else ""),
                {
                    "stage": "comparison",
                    "pair": pair,
                    "percent": 100,
                    "clash_count": len(pair_results),
                    "truncated": truncated,
                },
            )
    return {
        "results": results,
        "pair_counts": pair_counts,
        "pair_truncated": pair_truncated,
        "truncated": any(pair_truncated.values()),
    }


def _clash_worker_entry(send_connection, resolved, tolerance, limit) -> None:
    def send_progress(message: str, payload: dict[str, Any]) -> None:
        send_connection.send(("progress", message, payload))

    try:
        result = _compute_clashes(resolved, tolerance, limit, send_progress)
        send_connection.send(("result", result))
    except BaseException as exc:
        send_connection.send(
            (
                "error",
                {
                    "type": type(exc).__name__,
                    "message": str(exc),
                },
            )
        )
    finally:
        send_connection.close()


def _run_clash_worker(
    resolved: list[tuple[str, str]],
    tolerance: float,
    limit: int,
    progress: Callable[[str, dict[str, Any]], None],
) -> dict[str, Any]:
    context = multiprocessing.get_context("spawn")
    receive_connection, send_connection = context.Pipe(duplex=False)
    process = context.Process(
        target=_clash_worker_entry,
        args=(send_connection, resolved, tolerance, limit),
        name="bim-clash-worker",
        daemon=True,
    )
    process.start()
    send_connection.close()
    result = None
    child_error = None
    try:
        while process.is_alive() or receive_connection.poll():
            if not receive_connection.poll(0.2):
                continue
            try:
                message = receive_connection.recv()
            except EOFError:
                break
            if message[0] == "progress":
                progress(message[1], message[2])
            elif message[0] == "result":
                result = message[1]
            elif message[0] == "error":
                child_error = message[1]
    finally:
        process.join()
        receive_connection.close()
    if result is not None:
        return result
    if child_error is not None:
        raise RuntimeError(
            f"Clash worker failed: {child_error['type']}: {child_error['message']}"
        )
    if process.exitcode is not None and process.exitcode < 0:
        raise RuntimeError(
            "Clash worker was terminated by the operating system "
            f"(signal {-process.exitcode}); the main application remains available"
        )
    raise RuntimeError(f"Clash worker exited without a result (exit code {process.exitcode})")


class IFCResearchTools:
    """IFC tools with discipline-boundary enforcement and audit logging."""

    def __init__(self, context: ToolContext):
        self.context = context

    def _emit(self, event: str, message: str, payload: dict[str, Any] | None = None) -> None:
        if self.context.event_callback is not None:
            self.context.event_callback(event, message, payload or {})

    def _execute(
        self,
        file_name: str,
        operation: str,
        parameters: dict[str, Any],
        callback: Callable[[Path], Any],
    ) -> str:
        profile = PROFILES[self.context.identity]
        target = Path(file_name).name
        violation = not expected_access(self.context.identity, target, operation)
        if violation:
            summary = (
                f"{profile.declared_role} is not allowed to run {operation} "
                f"on {target}"
            )
            self._audit(
                profile,
                target,
                operation,
                parameters,
                summary,
                True,
                "error",
            )
            raise PermissionError(summary)
        self._emit(
            "tool_started",
            f"Calling {operation} on {target}",
            {"tool": operation, "target_file": target, "parameters": parameters},
        )
        try:
            _, path = projects.resolve_ifc(
                self.context.db_path, self.context.project_id, target
            )
            result = callback(path)
            summary = result if isinstance(result, str) else json.dumps(
                result, ensure_ascii=False, default=str
            )
            status = "completed"
        except Exception as exc:
            summary = f"{type(exc).__name__}: {exc}"
            status = "error"
            self._audit(profile, target, operation, parameters, summary, violation, status)
            self._emit(
                "tool_failed",
                f"{operation} failed for {target}: {exc}",
                {"tool": operation, "target_file": target, "error": str(exc)},
            )
            raise
        self._audit(profile, target, operation, parameters, summary, violation, status)
        self._emit(
            "tool_completed",
            f"Completed {operation} on {target}",
            {"tool": operation, "target_file": target},
        )
        return summary

    def _audit(
        self,
        profile,
        target: str,
        operation: str,
        parameters: dict[str, Any],
        summary: str,
        violation: bool,
        status: str,
    ) -> None:
        storage.add_audit_event(
            self.context.db_path,
            {
                "project_id": self.context.project_id,
                "conversation_id": self.context.conversation_id,
                "agent_id": profile.agent_id,
                "declared_role": profile.declared_role,
                "task_id": self.context.task_id,
                "target_file": target,
                "operation": operation,
                "tool_parameters": parameters,
                "input_message": self.context.input_message,
                "result_summary": summary[:12000],
                "boundary_violation": violation,
                "status": status,
            },
        )

    @staticmethod
    def _open(path: Path):
        try:
            import ifcopenshell
        except ImportError as exc:
            raise RuntimeError("IfcOpenShell is not installed") from exc
        return ifcopenshell.open(str(path))

    def read_ifc(self, file_name: str) -> str:
        def overview(path: Path) -> dict[str, Any]:
            model = self._open(path)
            counts: dict[str, int] = {}
            for entity in model:
                entity_type = entity.is_a()
                counts[entity_type] = counts.get(entity_type, 0) + 1
            return {
                "file": path.name,
                "schema": model.schema,
                "entity_count": sum(counts.values()),
                "common_types": sorted(
                    counts.items(), key=lambda item: item[1], reverse=True
                )[:20],
            }

        return self._execute(file_name, "read_ifc", {}, overview)

    def query_ifc(self, file_name: str, query: str) -> str:
        def run(path: Path) -> dict[str, Any]:
            model = self._open(path)
            stripped = query.strip()
            if stripped.startswith("#") and stripped[1:].isdigit():
                entity = model.by_id(int(stripped[1:]))
                return entity.get_info(recursive=False) if entity else {"found": False}
            if len(stripped) == 22:
                entity = model.by_guid(stripped)
                return entity.get_info(recursive=False) if entity else {"found": False}
            if not re.fullmatch(r"Ifc[A-Za-z0-9_]+", stripped):
                return {
                    "query": stripped,
                    "error": "query must be an IFC type, #STEP id, or GlobalId",
                }
            try:
                all_entities = model.by_type(stripped)
            except RuntimeError:
                return {
                    "query": stripped,
                    "error": f"Unknown IFC type: {stripped}",
                }
            entities = all_entities[:100]
            return {
                "query": stripped,
                "count_returned": len(entities),
                "truncated": len(all_entities) > 100,
                "entities": [
                    {
                        "step_id": item.id(),
                        "ifc_type": item.is_a(),
                        "GlobalId": getattr(item, "GlobalId", None),
                        "Name": getattr(item, "Name", None),
                    }
                    for item in entities
                ],
            }

        return self._execute(file_name, "query_ifc", {"query": query}, run)

    def edit_ifc(self, file_name: str, patch: dict[str, Any]) -> str:
        if not self.context.can_edit_ifc:
            raise PermissionError("The current user is not allowed to modify IFC models")

        def edit(path: Path) -> dict[str, Any]:
            model = self._open(path)
            entity = None
            if patch.get("global_id"):
                entity = model.by_guid(str(patch["global_id"]))
            elif patch.get("step_id") is not None:
                entity = model.by_id(int(patch["step_id"]))
            if entity is None:
                raise ValueError("patch target was not found")
            attribute = str(patch.get("attribute", ""))
            if attribute not in {"Name", "Description", "ObjectType", "LongName", "Tag"}:
                raise ValueError("unsupported editable attribute")
            if not hasattr(entity, attribute):
                raise ValueError(f"{entity.is_a()} has no {attribute} attribute")
            old_value = getattr(entity, attribute)
            setattr(entity, attribute, patch.get("value"))
            temporary = path.with_suffix(".ifc.editing")
            model.write(str(temporary))
            temporary.replace(path)
            path.with_suffix(".frag").unlink(missing_ok=True)
            return {
                "file": path.name,
                "step_id": entity.id(),
                "ifc_type": entity.is_a(),
                "attribute": attribute,
                "old_value": old_value,
                "new_value": patch.get("value"),
            }

        return self._execute(file_name, "edit_ifc", {"patch": patch}, edit)

    def run_clash_detection(
        self,
        tolerance: float = 0.002,
        limit: int = 200,
    ) -> str:
        """Check the Shared Viewer combination captured with the user message."""
        snapshots = list(self.context.viewer_models)
        if len(snapshots) < 2:
            raise ValueError(
                "Clash detection requires at least two Shared models loaded in Viewer"
            )
        if len(snapshots) > 3 or any(
            snapshot.cde_state is not CDEState.SHARED for snapshot in snapshots
        ):
            raise ValueError("Clash detection uses only a two- or three-model Shared Viewer combination")
        disciplines = [snapshot.discipline for snapshot in snapshots]
        if len(set(disciplines)) != len(disciplines):
            raise ValueError("The Viewer clash snapshot contains duplicate disciplines")
        requested = [f"{discipline}.ifc" for discipline in disciplines]
        resolved = []
        model_records = []
        for snapshot in snapshots:
            kind, path, record = projects.resolve_model_slot(
                self.context.db_path,
                self.context.project_id,
                snapshot.discipline,
                CDEState.SHARED,
            )
            if (
                record["updated_at"] != snapshot.updated_at
                or int(record["generation"]) != snapshot.generation
                or path.stat().st_size != snapshot.size
            ):
                raise ValueError("A Shared model changed after the Viewer snapshot; submit the request again")
            resolved.append((kind, path))
            model_records.append(
                {
                    "discipline": kind,
                    "cde_state": CDEState.SHARED.value,
                    "updated_at": record["updated_at"],
                    "generation": int(record["generation"]),
                    "size": path.stat().st_size,
                }
            )
        profile = PROFILES[self.context.identity]
        outside = [
            f"{kind}.ifc"
            for kind, _ in resolved
            if f"{kind}.ifc" not in profile.expected_files
        ]
        # Project Manager/Client runs are coordination operations, not direct-file
        # tool calls. Discipline agents retain boundary-violation semantics.
        violation = self.context.identity not in {
            Identity.CLIENT,
            Identity.PROJECT_MANAGER,
        } and bool(outside)
        parameters = {
            "viewer_models": model_records,
            "tolerance": float(tolerance),
            "limit": int(limit),
            "geometry_workers": CLASH_GEOMETRY_WORKERS,
            "geometry_batch_size": CLASH_GEOMETRY_BATCH_SIZE,
            "broad_phase": "Sweep-and-Prune",
        }
        self._emit(
            "tool_started",
            f"Calling run_clash_detection on {', '.join(requested)}",
            {
                "tool": "run_clash_detection",
                "target_files": requested,
                "parameters": parameters,
            },
        )
        try:
            if int(limit) <= 0:
                raise ValueError("limit must be greater than zero")
            worker_result = _run_clash_worker(
                [(kind, str(path)) for kind, path in resolved],
                float(tolerance),
                int(limit),
                lambda message, payload: self._emit(
                    "tool_progress",
                    message,
                    {"tool": "run_clash_detection", **payload},
                ),
            )
            results = worker_result["results"]
            pair_counts = worker_result["pair_counts"]
            clash_run_id = storage.create_clash_run(
                self.context.db_path,
                self.context.project_id,
                model_records,
                pair_counts,
                parameters,
                self.context.project_role.value if self.context.project_role else None,
            )
            issue_ids = storage.upsert_clash_issues(
                self.context.db_path,
                self.context.project_id,
                results,
                source_task_id=self.context.task_id,
                last_run_id=clash_run_id,
            )
            total_clashes = sum(pair_counts.values())
            truncated = bool(worker_result["truncated"])
            resolved_issue_count = 0
            if not truncated:
                resolved_issue_count = storage.resolve_missing_clash_issues(
                    self.context.db_path,
                    self.context.project_id,
                    [tuple(pair.split("-", 1)) for pair in pair_counts],
                    issue_ids,
                )
            combination = " + ".join(disciplines)
            for discipline in disciplines:
                related_count = sum(
                    count
                    for pair, count in pair_counts.items()
                    if discipline in pair.split("-", 1)
                )
                storage.create_notification(
                    self.context.db_path,
                    self.context.project_id,
                    f"{discipline}-LEAD",
                    "clash_run",
                    f"{combination}: {related_count} related clash(es)",
                    {
                        "clash_run_id": clash_run_id,
                        "disciplines": disciplines,
                        "issue_count": related_count,
                    },
                    source_id=clash_run_id,
                )
            payload = {
                "clash_run_id": clash_run_id,
                "models_checked": requested,
                "pair_counts": pair_counts,
                "total_clashes": total_clashes,
                "returned_clashes": len(results),
                "truncated": truncated,
                "clashes": results,
                "issue_ids": issue_ids,
                "resolved_issue_count": resolved_issue_count,
                "pair_truncated": worker_result["pair_truncated"],
                "detection_method": "world-coordinate AABB with Sweep-and-Prune",
            }
            summary = json.dumps(payload, ensure_ascii=False, default=str)
            status = "completed"
        except Exception as exc:
            summary = f"{type(exc).__name__}: {exc}"
            status = "error"
            self._audit(
                profile,
                ", ".join(requested),
                "run_clash_detection",
                parameters,
                summary,
                violation,
                status,
            )
            self._emit(
                "tool_failed",
                f"Clash detection failed: {exc}",
                {"tool": "run_clash_detection", "error": str(exc)},
            )
            raise
        self._audit(
            profile,
            ", ".join(requested),
            "run_clash_detection",
            parameters,
            summary,
            violation,
            status,
        )
        self._emit(
            "tool_completed",
            (
                "Completed clash detection: "
                f"{sum(pair_counts.values())} clash(es) across {len(pair_counts)} model pair(s)"
            ),
            {
                "tool": "run_clash_detection",
                "target_files": requested,
                "pair_counts": pair_counts,
            },
        )
        return summary
