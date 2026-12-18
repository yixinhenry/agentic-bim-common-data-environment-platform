"""Project drawings and the live generation overlay share one viewer selection."""

from hashlib import sha256
from pathlib import Path

import streamlit as st

from . import storage
from .cad_import.service import save_cad_reference
from .config import DB_PATH
from .coordination import read_scene
from .domain import CDEState, ProjectRole, role_discipline
from .live_design import DesignError
from .preview_channel import PreviewChannel


def _can_open_drawing(scope):
    project_id, role = scope
    return project_id is not None and role_discipline(ProjectRole(role)) == "ARC"


def save_drawing(project_id, role, upload):
    if not _can_open_drawing((project_id, role.value)):
        raise PermissionError("Only ARC team members can upload CAD drawings.")
    conversation = storage.ensure_role_conversation(DB_PATH, project_id, role)
    reference = save_cad_reference(
        DB_PATH, project_id, conversation, upload.name, upload, uploaded_by=role
    )
    if reference["status"] != "ready":
        raise ValueError(reference.get("error_text") or "CAD conversion failed.")
    return reference["id"]


def drawings(project_id, role):
    if not _can_open_drawing((project_id, role.value)):
        return {}
    conversation = storage.ensure_role_conversation(DB_PATH, project_id, role)
    references = storage.list_cad_references(
        DB_PATH, project_id, conversation_id=conversation, limit=100
    )
    return {r["id"]: r for r in references if r["status"] == "ready" and r["dxf_path"]}


def _remember_visibility():
    st.session_state["_generation_visible"] = st.session_state["generation_visible"]


def toggle(project_id, role):
    scope = (project_id, role.value)
    channel = st.session_state.get("_generation")
    # Streamlit can keep a session object after its defining module was reloaded.
    if channel is not None and (not isinstance(channel, PreviewChannel) or channel.scope != scope):
        channel.close()
        channel = None
    if channel is None:
        channel = PreviewChannel(scope)
        st.session_state["_generation"] = channel
    visible = st.session_state.get("_generation_visible", False)
    if st.session_state.get("generation_visible") != visible:
        st.session_state["generation_visible"] = visible
    visible = st.checkbox(
        "Visualize generation",
        key="generation_visible",
        on_change=_remember_visibility,
        help="Show live agent activity and intermediate geometry. Drawings and finished models are always visible.",
    )
    channel.set_visible(visible)
    return channel


def arc_layout_reference(project_id):
    record = storage.model_slots(DB_PATH, project_id)[("ARC", CDEState.WIP.value)]
    path = Path(record["path"])
    key = f"layout-{record['generation']}-{path.stat().st_mtime_ns}"
    return key, {"layout_path": path, "original_filename": record["original_filename"]}


def wip_layout_message(channel, prompt):
    """Route the default IFC view without loading floor geometry for ordinary tasks."""
    from .layout_import import read_ifc_scene

    project_id = channel.scope[0]
    try:
        key, ref = arc_layout_reference(project_id)

        def load():
            return read_ifc_scene(ref["layout_path"], ref["original_filename"])

        answer = channel.request_wip_layout(prompt, key, load)
        if answer is not None:
            st.session_state.viewer_model_override = {"project_id": project_id, "layout": key}
            return "Opening a separate 2D layout. The ARC WIP stays unchanged. " + answer
    except (DesignError, ValueError) as exc:
        return str(exc)
    except (KeyError, OSError, RuntimeError):
        return "Unable to open a layout from this ARC WIP. Check the file and its space boundaries."
    return None


def show_drawing(channel, url, key, reference=None):
    if key != channel.key:
        try:
            if not _can_open_drawing(channel.scope) or not reference:
                raise ValueError("Drawing is unavailable for this role.")
            if "layout_path" in reference:
                from .layout_import import read_ifc_scene

                scene = read_ifc_scene(
                    reference["layout_path"], reference["original_filename"]
                )
            else:
                if key != reference["id"]:
                    raise ValueError("Drawing is unavailable for this role.")
                scene = read_scene(
                    Path(reference["dxf_path"]),
                    reference["original_filename"],
                    reference["analysis"],
                )
            channel.show(key, scene)
        except Exception as exc:
            channel.show(None, None)
            st.error(f"Unable to display the drawing. {exc}")
            return
    # A fresh URL on role changes also discards the previous document's canvas.
    instance = sha256(channel.token.encode()).hexdigest()[:16]
    st.iframe(f"{url}/generation.html?instance={instance}#{channel.token}", height=720)


def design_message(channel, prompt):
    if not prompt:
        return (
            "Drawing loaded. Describe the building and specify the number of storeys."
        )
    try:
        return channel.request(prompt)
    except (DesignError, ValueError) as exc:
        return str(exc)
