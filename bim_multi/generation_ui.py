"""Project drawings and the live generation overlay share one viewer selection."""

from hashlib import sha256
from pathlib import Path

import streamlit as st

from . import storage
from .cad_import.service import save_cad_reference
from .config import DATA_DIR, DB_PATH
from .coordination import read_scene, sample_scene
from .domain import ProjectRole, role_discipline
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
    if channel and channel.scope != scope:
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


def local_layouts():
    """Optional local demonstration floors. These files stay outside the repository."""
    paths = sorted((DATA_DIR / "layout_examples").glob("*.ifc"))
    choices = {}
    for path in paths:
        choices[
            "layout-"
            + sha256((path.name + str(path.stat().st_mtime_ns)).encode()).hexdigest()[
                :16
            ]
        ] = {
            "layout_path": path,
            "original_filename": path.name,
            "example": True,
        }
    return choices


def local_example():
    choices = {"sample": None, **local_layouts()}
    if len(choices) == 1:
        return "sample", None
    selected = st.selectbox(
        "Drawing or model",
        list(choices),
        format_func=lambda k: (
            "Example · HK18 typical housing floor"
            if k == "sample"
            else "IFC layout · " + choices[k]["original_filename"]
        ),
        label_visibility="collapsed",
        key="local-floor",
    )
    return selected, choices[selected]


def show_drawing(channel, url, key, reference=None):
    if key != channel.key:
        try:
            if key == "sample":
                scene = sample_scene()
            elif reference and "layout_path" in reference:
                from .layout_import import read_ifc_scene

                scene = read_ifc_scene(
                    reference["layout_path"], reference["original_filename"]
                )
            else:
                if (
                    not _can_open_drawing(channel.scope)
                    or not reference
                    or key != reference["id"]
                ):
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


def standalone_chat(channel):
    st.subheader("Design chat")
    history = st.session_state.setdefault("_standalone_design", [])
    with st.container(height=490, border=True):
        for role, message in history:
            with st.chat_message(role):
                st.markdown(message)
    message = st.chat_input(
        "Adjust a room, move a door or describe a building", key="standalone_design"
    )
    if message:
        answer = design_message(channel, message)
        history.extend(
            [
                ("user", message),
                (
                    "assistant",
                    answer or "Create a project to use the general project chat.",
                ),
            ]
        )
        st.rerun()
