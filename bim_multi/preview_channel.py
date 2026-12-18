"""Session-scoped CAD jobs. Long polls return the latest state, never a playback queue."""

import secrets
import threading
from collections import deque
from weakref import WeakValueDictionary

from . import config
from .design_brief import View, interpret
from .live_design import DesignError, ModelTools, run_design

_channels = WeakValueDictionary()
_lock = threading.Lock()


class PreviewChannel:
    def __init__(self, scope, *, tools_factory=None):
        self.scope = scope
        self.token = secrets.token_urlsafe(32)
        self.key = self.scene = self.source = None
        self.version = self.revision = 0
        self._brief = None
        self._status = ""
        self._changed = threading.Condition()
        self._closed = False
        self._visible = False
        self._ifc_slots = ()
        self._job = self._result = self._live = self._view = None
        self._factory = tools_factory or (ModelTools if config.API_KEY else None)
        with _lock:
            _channels[self.token] = self

    def _notify(self):
        self.revision += 1
        self._changed.notify_all()

    @property
    def status(self):
        return self._status

    @status.setter
    def status(self, text):
        with self._changed:
            if text != self._status:
                self._status = text
                self._notify()

    def _discard(self):
        if self._job:
            self._job.set()
        self._job = self._result = self._live = self._view = None
        self.version += 1
        self._notify()

    def show(self, key, scene):
        with self._changed:
            self._discard()
            self._brief = None
            self.key = key
            self.scene = self.source = scene
            self._status = ""

    def select_models(self, slots):
        """Accept only the model tuple selected by the server-side role filter."""
        with self._changed:
            self._ifc_slots = slots

    def project_plan(self, db_path):
        from . import projects
        from .preview_ifc import read_models

        with self._changed:
            slots = self._ifc_slots
            if not slots or self._closed:
                raise ValueError("No active project models.")
        paths = {
            kind: projects.resolve_ifc(db_path, self.scope[0], kind + ".ifc", state)[1]
            for kind, state in slots
        }
        drawing = read_models(paths)
        with self._changed:
            if self._closed or self._ifc_slots != slots:
                raise ValueError("The model selection changed.")
        return drawing

    def set_visible(self, visible):
        """Change the live overlay without replacing the study or cancelling work."""
        with self._changed:
            if visible != self._visible:
                self._visible = visible
                self._notify()

    def snapshot(self, known_version, after=None):
        with self._changed:
            if after is not None:
                self._changed.wait_for(
                    lambda: (
                        self._closed
                        or self.revision != after
                        or str(self.version) != known_version
                    ),
                    timeout=8,
                )
            if self._closed:
                raise ValueError("Preview closed.")
            data = {
                "version": self.version,
                "revision": self.revision,
                "status": self.status if self._visible else "",
                "visualize": self._visible,
                "view": self._view,
                "model": config.MODEL_NAME if self._factory else None,
            }
            if str(self.version) != known_version:
                data["scene"] = self.source
            if after != self.revision or "scene" in data:
                live = self._live
                if not self._visible and live and live["state"] != "complete":
                    data["status"] = (
                        "Generating…" if live["state"] == "running" else live["phase"]
                    )
                    live = None
                data["live"] = (
                    None
                    if live is None
                    else {
                        **live,
                        "agents": live["agents"].copy(),
                        "events": list(live["events"]) if self._visible else [],
                        "walls": live["walls"].copy(),
                        "wallAgents": live["wallAgents"].copy(),
                        "rejected": live["rejected"].copy(),
                        "routes": live["routes"].copy(),
                        "placed": live["placed"].copy(),
                    }
                )
            return data

    def request(self, prompt):
        """Interpret chat on the Streamlit thread. Only a complete brief can start a job."""
        with self._changed:
            if self._closed or not self.source or self.source.get("meshes"):
                return None
            version, previous = self.version, self._brief
            if self._job and prompt.lower().strip(" !.。！") in {
                "stop",
                "cancel",
                "stop generation",
                "取消",
                "停止",
                "停止生成",
                "停止建模",
                "取消生成",
            }:
                self.cancel(version)
                return "Generation stopped. The partial model is still visible."
        if not self._factory:
            return "Set DEEPSEEK_API_KEY to use live design agents."
        self.status = "Planner · Interpreting your request"
        try:
            tool = self._factory()
            try:
                answer = interpret(prompt, previous, tool)
            finally:
                tool.close()
        finally:
            self.status = ""
        with self._changed:
            if self._closed or version != self.version:
                raise DesignError("The drawing changed. Please send the request again.")
            if isinstance(answer, View):
                if not self._live or self._live["state"] != "complete":
                    return "The requested model is not ready."
                if answer.layer in ("mep", "both") and not self._live["routes"]:
                    return "This model contains only ARC."
                if (
                    answer.level is not None
                    and not 1 <= answer.level <= self._live["built"]
                ):
                    return f"Choose a level between 1 and {self._live['built']}."
                self._view = {**vars(answer), "id": self.revision + 1}
                self._notify()
                return "Updated the view of the current model."
            if answer == "other":
                return None
            if answer == "stop":
                if not self._job:
                    return "There is no active design job."
                self.cancel(version)
                return "Generation stopped. The partial model is still visible."
            if answer == "status":
                return self._live["phase"] if self._live else "No design has started."
            if self._job:
                return "A design is running. Ask to stop it before requesting a new design."
            self._brief = answer
            if answer.storeys is None:
                return "How many storeys should the building have? I will repeat the selected floor plan."
            self.start(version, answer)
            kind = "ARC and MEP" if answer.mode == "mep" else "ARC"
            if answer.mode == "arc":
                detail = "The agents will build and verify the architectural profiles."
            elif self.source["automatic"]:
                detail = "The agents will route services to 18 flats per level and check the core and four wings."
            else:
                detail = "This drawing lacks HK18 annotations. The study will route three services along a clear corridor."
            return (
                f"Started a {answer.storeys}-storey {kind} study. "
                f"Each level uses the selected floor plan at {answer.height:g} m floor-to-floor. "
                f"{detail}"
            )

    def start(self, version, brief):
        with self._changed:
            if self._closed or version != self.version or not self.source:
                raise ValueError("Drawing changed. Refresh the workspace.")
            if self._job:
                raise ValueError("Generation already running.")
            if not self._factory:
                raise ValueError("Configure DEEPSEEK_API_KEY to run the design agents.")
            if self.source.get("meshes") or not (
                self.source["walls"] or self.source["slab"]
            ):
                raise DesignError("Select a CAD plan with wall or slab profiles.")
            if (
                not brief.storeys
                or not 1 <= brief.storeys <= 100
                or brief.mode not in ("arc", "mep")
            ):
                raise DesignError("Specify the number of storeys and the model type.")
            if brief.storeys * (len(self.source["walls"]) + 150) > 30000:
                raise DesignError(
                    "This study is too large. Try fewer storeys or a simpler floor plan."
                )
            self._discard()
            stop = self._job = threading.Event()
            self.scene = self.source
            self._live = dict(
                mode=brief.mode,
                storeys=brief.storeys,
                height=brief.height,
                built=1,
                state="running",
                phase="Starting agents",
                agents={},
                events=deque(maxlen=384),
                rejected={},
                slabProfile=None,
                walls=[],
                wallAgents=[],
                slab=False,
                routes=[],
                placed=[],
                step=None,
            )
            worker = threading.Thread(
                target=self._run,
                args=(stop, self.source, brief),
                daemon=True,
                name="live-cad",
            )
            worker.start()
            return {"version": self.version}

    def _run(self, stop, source, brief):
        def publish(agent, state, text, focus, patch):
            with self._changed:
                if self._job is not stop or stop.is_set():
                    raise DesignError("Generation stopped.")
                live = self._live
                if state == "phase":
                    live["phase"] = text
                    live["agents"].clear()
                else:
                    live["agents"][agent] = {
                        "state": state,
                        "text": text,
                        "focus": focus,
                    }
                if state != "geometry":
                    live["events"].append(
                        {
                            "id": live["events"][-1]["id"] + 1 if live["events"] else 1,
                            "agent": agent,
                            "state": state,
                            "text": text,
                        }
                    )
                if "routes" in patch:
                    live["routes"].extend(patch["routes"])
                if "placed" in patch:
                    live["placed"].append(patch["placed"])
                if "wall" in patch:
                    live["walls"].append(patch["wall"])
                    live["wallAgents"].append(agent)
                if "rejected" in patch:
                    live["rejected"][agent] = patch["rejected"]
                for key in ("slab", "step", "built", "slabProfile"):
                    if key in patch:
                        live[key] = patch[key]
                if self._visible:
                    self._notify()

        try:
            model = self._factory()
            try:
                scene, content = run_design(source, brief, model, publish, stop)
            finally:
                model.close()
        except Exception as error:
            with self._changed:
                if self._job is stop:
                    self._job = None
                    detail = (
                        str(error)
                        if isinstance(error, (DesignError, ValueError))
                        else "Unable to build or verify the model."
                    )
                    self._live.update(state="failed", phase=detail[:210], agents={})
                    self._notify()
            return
        with self._changed:
            if self._job is stop and not stop.is_set():
                self._job = None
                self.scene, self._result = scene, content
                self._live.update(state="complete", phase="Model ready", agents={})
                self._notify()

    def cancel(self, version):
        with self._changed:
            if version != self.version or not self._job:
                raise ValueError("This job is no longer active.")
            self._job.set()
            self._job = None
            self._live.update(state="stopped", phase="Generation stopped", agents={})
            self._notify()
            return {"version": self.version}

    def export(self, version, layer):
        from .preview_ifc import preview_ifc

        with self._changed:
            if version != self.version or not self._result:
                raise ValueError("No completed model available.")
            scene = self.scene
            if layer == ("both" if scene["runs"] else "arc"):
                return self._result
        return preview_ifc(scene, layer)

    def close(self):
        with _lock:
            _channels.pop(self.token, None)
        with self._changed:
            self._closed = True
            self._discard()
            self.source = self.scene = None


def find_channel(token):
    with _lock:
        return _channels.get(token)
