from __future__ import annotations

from bim_multi.domain import (
    MOD_ROLE_DETAILS,
    ROLE_PERMISSION_CODES,
    ROLE_PROFILES,
    CDEState,
    ProjectRole,
)
from bim_multi.prompts import role_can_access_state, system_prompt_for_role


def test_all_role_permissions_match_the_cde_reference() -> None:
    assert len(ROLE_PERMISSION_CODES) == 26
    common = ("P01", "P07", "P10", "P11", "P15", "P17")
    for role, (_, _, query, property_edit, geometry_edit) in MOD_ROLE_DETAILS.items():
        assert ROLE_PERMISSION_CODES[role] == common + (
            query,
            property_edit,
            geometry_edit,
        )


def test_state_prompt_combines_role_and_current_cde_permissions() -> None:
    shared = system_prompt_for_role("Base", ProjectRole.PM_BIM, CDEState.SHARED)
    assert "P14" in shared
    assert "Current CDE state: Shared" in shared
    assert "Shared access requires P02 and is read-only" in shared
    assert "has state access" in shared

    denied = system_prompt_for_role("Base", ProjectRole.CL_REP, CDEState.WIP)
    assert "Current CDE state: WIP" in denied
    assert "has no access to this CDE state" in denied
    assert "B01 always applies" in denied


def test_arc_interior_explicitly_owns_wip_door_deletion() -> None:
    interior_policy = ROLE_PROFILES[ProjectRole.ARC_MOD_INTERIOR].prompt_policy
    assert "IfcDoor elements in ARC WIP" in interior_policy
    assert "P0902 explicitly authorizes deleting an IfcDoor" in interior_policy
    assert "root.remove_product" in interior_policy

    other_arc_roles = (
        ProjectRole.ARC_MOD_SHELL,
        ProjectRole.ARC_MOD_FACADE,
        ProjectRole.ARC_MOD_FIRE,
        ProjectRole.ARC_MOD_SITE,
        ProjectRole.ARC_CHK,
        ProjectRole.ARC_LEAD,
    )
    assert all(
        "authorizes deleting an IfcDoor" not in ROLE_PROFILES[role].prompt_policy
        for role in other_arc_roles
    )

    prompt = system_prompt_for_role(
        "Base", ProjectRole.ARC_MOD_INTERIOR, CDEState.WIP
    )
    assert "root.remove_product" in prompt
    assert "Current CDE state: WIP" in prompt


def test_role_state_access_is_prompt_only_and_follows_permission_codes() -> None:
    assert role_can_access_state(ProjectRole.ARC_MOD_SHELL, CDEState.WIP)
    assert not role_can_access_state(ProjectRole.ARC_MOD_SHELL, CDEState.SHARED)
    assert not role_can_access_state(ProjectRole.ARC_MOD_SHELL, CDEState.PUBLISHED)
    assert role_can_access_state(ProjectRole.ARC_CHK, CDEState.WIP)
    assert not role_can_access_state(ProjectRole.ARC_CHK, CDEState.SHARED)
    assert role_can_access_state(ProjectRole.CL_APP, CDEState.PUBLISHED)
    assert role_can_access_state(ProjectRole.PM_BIM, CDEState.ARCHIVED)
