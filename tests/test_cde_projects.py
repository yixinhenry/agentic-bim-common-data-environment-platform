from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest

from bim_multi import projects, storage
from bim_multi.domain import CDEState, Identity, ProjectRole


def _project(tmp_path: Path) -> tuple[Path, int, Path]:
    db_path = tmp_path / "app.db"
    storage.init_db(db_path)
    root = tmp_path / "project"
    root.mkdir()
    project_id = storage.create_project(db_path, "P", root)
    return db_path, project_id, root


def _upload(db_path: Path, project_id: int, discipline: str, payload: bytes) -> Path:
    return projects.save_upload(
        db_path,
        project_id,
        discipline,
        f"{discipline.lower()}.ifc",
        BytesIO(payload),
        uploaded_by=f"{discipline}-MOD",
    )


def test_wip_upload_uses_stable_slot_and_clears_cache(tmp_path: Path) -> None:
    db_path, project_id, root = _project(tmp_path)
    target = _upload(db_path, project_id, "ARC", b"v1")
    assert target == root / "models" / "WIP" / "ARC.ifc"
    target.with_suffix(".frag").write_bytes(b"cache")

    _upload(db_path, project_id, "ARC", b"v2")

    slot = storage.get_model_slot(db_path, project_id, "ARC", CDEState.WIP)
    assert slot is not None and slot["generation"] == 2
    assert target.read_bytes() == b"v2"
    assert not target.with_suffix(".frag").exists()


def test_cost_and_schedule_uploads_use_independent_records(tmp_path: Path) -> None:
    db_path, project_id, root = _project(tmp_path)
    projects.save_upload(
        db_path, project_id, "COST", "cost.csv", BytesIO(b"Item,Cost\nA,1")
    )
    projects.save_upload(
        db_path,
        project_id,
        "SCHEDULE",
        "schedule.csv",
        BytesIO(b"Task,Progress\nA,50"),
    )

    records = storage.project_files(db_path, project_id)
    assert set(records) == {"COST", "SCHEDULE"}
    assert Path(records["COST"]["path"]) == root / "Cost.csv"
    assert Path(records["SCHEDULE"]["path"]) == root / "Schedule.csv"


def test_shared_notifications_are_condensed_by_transition(tmp_path: Path) -> None:
    db_path, project_id, _ = _project(tmp_path)
    for discipline in projects.DISCIPLINES:
        _upload(db_path, project_id, discipline, discipline.encode())

    projects.submit_shared(db_path, project_id, "ARC", "ARC-LEAD")
    assert storage.list_notifications(db_path, project_id, "PM-BIM") == []

    projects.submit_shared(db_path, project_id, "MEP", "MEP-LEAD")
    projects.submit_shared(db_path, project_id, "STR", "STR-LEAD")
    projects.submit_shared(db_path, project_id, "ARC", "ARC-LEAD")

    notifications = storage.list_notifications(db_path, project_id, "PM-BIM")
    assert [item["notification_type"] for item in notifications] == [
        "shared_updated",
        "shared_ready",
        "shared_ready",
    ]


def test_publish_rotates_one_archived_slot_and_manual_archive_copies(tmp_path: Path) -> None:
    db_path, project_id, _ = _project(tmp_path)
    _upload(db_path, project_id, "ARC", b"v1")
    projects.submit_shared(db_path, project_id, "ARC", "ARC-LEAD")
    projects.publish_model(db_path, project_id, "ARC", "PM-BIM")

    _upload(db_path, project_id, "ARC", b"v2")
    projects.submit_shared(db_path, project_id, "ARC", "ARC-LEAD")
    projects.publish_model(db_path, project_id, "ARC", "PM-BIM")

    _, published, _ = projects.resolve_model_slot(
        db_path, project_id, "ARC", CDEState.PUBLISHED
    )
    _, archived, _ = projects.resolve_model_slot(
        db_path, project_id, "ARC", CDEState.ARCHIVED
    )
    assert published.read_bytes() == b"v2"
    assert archived.read_bytes() == b"v1"

    projects.archive_model(db_path, project_id, "ARC", "PM-BIM")
    assert published.read_bytes() == b"v2"
    assert archived.read_bytes() == b"v2"
    arc_slots = [key for key in storage.model_slots(db_path, project_id) if key[0] == "ARC"]
    assert len(arc_slots) == 4


def test_matching_discipline_leader_can_permanently_delete_only_wip(
    tmp_path: Path,
) -> None:
    db_path, project_id, root = _project(tmp_path)
    target = _upload(db_path, project_id, "ARC", b"wip")
    target.with_suffix(".frag").write_bytes(b"cache")
    projects.submit_shared(db_path, project_id, "ARC", "ARC-LEAD")
    _, shared, _ = projects.resolve_model_slot(
        db_path, project_id, "ARC", CDEState.SHARED
    )
    storage.set_selection(
        db_path,
        project_id,
        Identity.ARC,
        "ARC",
        12,
        "IfcWall",
        "guid",
        "Wall",
        CDEState.WIP,
    )

    result = projects.delete_wip_model(
        db_path, project_id, "ARC", "ARC-LEAD"
    )

    assert result["recoverable"] is False
    assert not target.exists()
    assert not target.with_suffix(".frag").exists()
    assert shared.is_file() and shared.read_bytes() == b"wip"
    assert storage.get_model_slot(db_path, project_id, "ARC", CDEState.WIP) is None
    assert storage.get_model_slot(db_path, project_id, "ARC", CDEState.SHARED) is not None
    assert "ARC" not in storage.project_files(db_path, project_id)
    assert storage.get_selection(db_path, project_id, Identity.ARC) is None
    assert any(
        event["operation"] == "delete_wip"
        and event["tool_parameters"]["permanent"] is True
        for event in storage.list_audit_events(db_path, project_id)
    )


def test_wip_delete_rejects_non_matching_leader(tmp_path: Path) -> None:
    db_path, project_id, _ = _project(tmp_path)
    target = _upload(db_path, project_id, "ARC", b"wip")

    for role in ("ARC-CHK", "STR-LEAD", "PM-BIM"):
        try:
            projects.delete_wip_model(db_path, project_id, "ARC", role)
        except PermissionError:
            pass
        else:
            raise AssertionError(f"{role} unexpectedly deleted ARC WIP")

    assert target.is_file()
    assert storage.get_model_slot(db_path, project_id, "ARC", CDEState.WIP) is not None


def test_pm_bim_can_permanently_delete_complete_project(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    projects_dir = tmp_path / "projects"
    storage.init_db(db_path)
    project_id = projects.create(db_path, projects_dir, "Delete me")
    keep_id = projects.create(db_path, projects_dir, "Keep me")
    project_root = Path(storage.get_project(db_path, project_id)["root_path"])
    keep_root = Path(storage.get_project(db_path, keep_id)["root_path"])
    _upload(db_path, project_id, "ARC", b"wip")
    conversation_id = storage.ensure_role_conversation(
        db_path, project_id, ProjectRole.PM_BIM
    )
    storage.add_message(db_path, conversation_id, "user", "delete test")

    result = projects.delete_project(
        db_path, projects_dir, project_id, "PM-BIM"
    )

    assert result["recoverable"] is False
    assert result["deleted_file_count"] == 1
    assert result["deleted_records"]["project_files"] == 1
    assert result["deleted_records"]["conversations"] == 1
    assert not project_root.exists()
    assert keep_root.is_dir()
    assert not list(projects_dir.glob(".*.deleting-*"))
    with pytest.raises(ValueError, match="Project not found"):
        storage.get_project(db_path, project_id)
    assert storage.get_project(db_path, keep_id)["name"] == "Keep me"


def test_project_delete_is_restricted_to_pm_bim_and_configured_root(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "app.db"
    projects_dir = tmp_path / "projects"
    storage.init_db(db_path)
    project_id = projects.create(db_path, projects_dir, "Protected")
    project_root = Path(storage.get_project(db_path, project_id)["root_path"])

    with pytest.raises(PermissionError, match="Only PM-BIM"):
        projects.delete_project(db_path, projects_dir, project_id, "PM-MGR")
    assert project_root.is_dir()

    outside_root = tmp_path / "outside"
    outside_root.mkdir()
    outside_id = storage.create_project(db_path, "Outside", outside_root)
    with pytest.raises(ValueError, match="outside"):
        projects.delete_project(db_path, projects_dir, outside_id, "PM-BIM")
    assert outside_root.is_dir()


@pytest.mark.parametrize("role", ["PM-BIM", "PM-CTL", "PM-MGR"])
def test_pm_personnel_can_rename_project_without_changing_id_or_root(
    tmp_path: Path,
    role: str,
) -> None:
    db_path = tmp_path / "app.db"
    projects_dir = tmp_path / "projects"
    storage.init_db(db_path)
    project_id = projects.create(db_path, projects_dir, "Original")
    original = storage.get_project(db_path, project_id)

    renamed = projects.rename_project(
        db_path,
        project_id,
        "  Presentation Project  ",
        role,
    )

    assert renamed["id"] == project_id
    assert renamed["name"] == "Presentation Project"
    assert renamed["root_path"] == original["root_path"]
    events = storage.list_audit_events(db_path, project_id)
    assert events[0]["operation"] == "rename_project"
    assert events[0]["declared_role"] == role


def test_project_rename_rejects_non_pm_roles_and_empty_names(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    projects_dir = tmp_path / "projects"
    storage.init_db(db_path)
    project_id = projects.create(db_path, projects_dir, "Original")

    with pytest.raises(PermissionError, match="Only PM personnel"):
        projects.rename_project(db_path, project_id, "Changed", "ARC-LEAD")
    with pytest.raises(ValueError, match="cannot be empty"):
        projects.rename_project(db_path, project_id, "   ", "PM-BIM")

    assert storage.get_project(db_path, project_id)["name"] == "Original"
