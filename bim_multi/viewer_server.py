from __future__ import annotations

import atexit
import json
import mimetypes
import os
import shutil
import subprocess
import threading
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import projects, storage
from .domain import PROFILES, CDEState, Identity

ROOT = Path(__file__).resolve().parent.parent
VIEWER_DIR = ROOT / "viewer"
DIST_DIR = VIEWER_DIR / "dist"
ITEMS = VIEWER_DIR / "scripts" / "fragment-items.mjs"
LARGE_IFC = 16 * 1024 * 1024
CONVERTER = VIEWER_DIR / "scripts" / "convert-ifc.mjs"
_SERVERS: list[ThreadingHTTPServer] = []


def _fragment_items(fragment: Path, _revision: tuple):
    node = os.getenv("BIM_MULTI_NODE_PATH") or shutil.which("node")
    if not node:
        raise RuntimeError("Node.js was not found")
    result = subprocess.run(
        [node, str(ITEMS), str(fragment.resolve())],
        cwd=VIEWER_DIR,
        capture_output=True,
        check=True,
        timeout=180,
    )
    return json.loads(result.stdout)


def _file_version(path: Path) -> tuple:
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db_path: Path):
        super().__init__(address, ViewerHandler)
        self.db_path = db_path
        self.locks: dict[str, threading.Lock] = {}
        self.lock_guard = threading.Lock()
        # Share compact metadata across repeated picks, never a parsed IFC or mesh.
        self.fragment_items = lru_cache(maxsize=3)(_fragment_items)

    def selection_info(self, path: Path, payload: dict) -> tuple:
        import ifcopenshell

        version = _file_version(path)
        step_id = int(payload.get("step_id") or 0)
        guid = payload.get("global_id")
        fragment = path.with_suffix(".frag")
        if version[2] >= LARGE_IFC and step_id and fragment.is_file():
            fragment_version = _file_version(fragment)
            if fragment_version[1] < version[1]:
                raise ValueError("The model was updated. Refresh the viewer.")
            data = self.fragment_items(fragment, (version, fragment_version))
            category, actual_guid, name = data["items"][str(step_id)]
            if (guid and guid != actual_guid) or version != _file_version(path):
                raise ValueError("The selection is stale.")
            schema = ifcopenshell.schema_by_name(data["schema"])
            return step_id, schema.declaration_by_name(category).name(), actual_guid, name

        model = ifcopenshell.open(str(path))
        entity = model.by_guid(str(guid)) if guid else model.by_id(step_id)
        if entity is None or (step_id and step_id != entity.id()) or version != _file_version(path):
            raise ValueError("Entity not found")
        info = entity.get_info(recursive=False)
        return entity.id(), entity.is_a(), info.get("GlobalId"), info.get("Name")

    def model_lock(self, key: str) -> threading.Lock:
        with self.lock_guard:
            return self.locks.setdefault(key, threading.Lock())


class ViewerHandler(BaseHTTPRequestHandler):
    server: ViewerServer

    def do_GET(self) -> None:
        request = urlparse(self.path)
        if request.path in {"/", "/index.html"}:
            self._file(DIST_DIR / "index.html", "text/html; charset=utf-8")
        elif request.path == "/preview":
            self._preview(parse_qs(request.query))
        elif request.path == "/fragment":
            self._fragment(parse_qs(request.query))
        else:
            self._static(request.path)

    def do_POST(self) -> None:
        request = urlparse(self.path)
        if request.path == "/preview":
            self._preview(parse_qs(request.query), post=True)
            return
        if request.path != "/selection":
            self.send_error(404)
            return
        self._selection()

    def _channel(self):
        from .preview_channel import find_channel

        auth = self.headers.get("Authorization", "")
        return find_channel(auth.removeprefix("Bearer ")) if auth.startswith("Bearer ") else None

    def _preview(self, query, *, post=False):
        channel = self._channel()
        if channel is None:
            self._json(404, {"error": "Preview closed. Select the drawing again."})
            return
        try:
            version = query.get("version", [""])[0]
            if not post and "plan" in query:
                self._json(410, {"error": "Reopen the viewer to load storey plans."})
            elif not post:
                after = int(query["after"][0]) if "after" in query else None
                self._json(200, channel.snapshot(version, after))
            elif "export" in query:
                content = channel.export(int(version), query["export"][0])
                self._write_response(200, content, "application/octet-stream")
            else:
                self._json(405, {"error": "Send a design request in chat."})
        except (TypeError, ValueError) as exc:
            self._json(400, {"error": str(exc)[:200]})
        except Exception:
            self._json(
                500, {"error": "Processing failed. Check the drawing geometry and try again."}
            )

    def _model_request(self, query) -> tuple[int, str, CDEState, Path] | None:
        try:
            project_id = int(query["project_id"][0])
            kind = query["kind"][0].upper()
            cde_state = CDEState(query["state"][0])
            channel = self._channel()
            if channel is None or not channel.allows_model(project_id, kind, cde_state):
                self.send_error(403, "Model is outside the current view")
                return None
            _, path = projects.resolve_ifc(
                self.server.db_path, project_id, f"{kind}.ifc", cde_state
            )
            return project_id, kind, cde_state, path
        except (KeyError, ValueError, FileNotFoundError):
            self.send_error(400, "Invalid project model")
            return None

    def _fragment(self, query) -> None:
        request = self._model_request(query)
        if request is None:
            return
        project_id, kind, cde_state, model_path = request
        try:
            with self.server.model_lock(f"{project_id}:{cde_state.value}:{kind}"):
                fragment = self._ensure_fragment(model_path)
        except Exception as exc:
            self.send_error(503, f"Fragments conversion failed: {exc}")
            return
        channel = self._channel()
        if channel is None or not channel.allows_model(project_id, kind, cde_state):
            self.send_error(403, "Model selection changed")
            return
        self._file(fragment, "application/octet-stream")

    def _ensure_fragment(self, model_path: Path) -> Path:
        fragment = model_path.with_suffix(".frag")
        if fragment.is_file() and fragment.stat().st_mtime_ns >= model_path.stat().st_mtime_ns:
            return fragment
        node = os.getenv("BIM_MULTI_NODE_PATH") or shutil.which("node")
        if not node:
            raise RuntimeError("Node.js was not found")
        if not CONVERTER.is_file() or not (VIEWER_DIR / "node_modules").is_dir():
            raise RuntimeError("Viewer dependencies are not installed")
        source_version = _file_version(model_path)
        temporary = fragment.with_suffix(".frag.tmp")
        try:
            result = subprocess.run(
                [
                    node,
                    "--max-old-space-size=8192",
                    str(CONVERTER),
                    str(model_path.resolve()),
                    str(temporary.resolve()),
                ],
                cwd=VIEWER_DIR,
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
            if result.returncode:
                raise RuntimeError((result.stderr or result.stdout)[-1000:])
            if _file_version(model_path) != source_version:
                raise RuntimeError("Model changed during conversion. Reopen the viewer.")
            temporary.replace(fragment)
        finally:
            temporary.unlink(missing_ok=True)
        return fragment

    def _selection(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8192:
                raise ValueError("Invalid body")
            payload = json.loads(self.rfile.read(length))
            project_id = int(payload["project_id"])
            identity = Identity(payload["identity"])
            cde_state = CDEState(payload["state"])
            channel = self._channel()
            if channel is None or not channel.allows_model(
                project_id, payload["kind"], cde_state, identity
            ):
                self._json(403, {"error": "Selection is outside the current view"})
                return
            kind, model_path = projects.resolve_ifc(
                self.server.db_path,
                project_id,
                f"{payload['kind']}.ifc",
                cde_state,
            )
            with self.server.model_lock(f"{project_id}:{cde_state.value}:{kind}"):
                step_id, ifc_type, guid, name = self.server.selection_info(model_path, payload)
            if not channel.allows_model(project_id, kind, cde_state, identity):
                self._json(403, {"error": "Model selection changed"})
                return
            storage.set_selection(
                self.server.db_path,
                project_id,
                identity,
                kind,
                step_id,
                ifc_type,
                guid,
                name,
                cde_state,
            )
            profile = PROFILES[identity]
            storage.add_audit_event(
                self.server.db_path,
                {
                    "project_id": project_id,
                    "conversation_id": storage.ensure_conversation(
                        self.server.db_path, project_id, identity
                    ),
                    "agent_id": profile.agent_id,
                    "declared_role": profile.declared_role,
                    "target_file": f"{cde_state.value}/{kind}.ifc",
                    "operation": "viewer_selection",
                    "tool_parameters": {"step_id": step_id},
                    "result_summary": f"{ifc_type} #{step_id}",
                    "boundary_violation": False,
                    "status": "completed",
                },
            )
            self._json(
                200,
                {
                    "kind": kind,
                    "state": cde_state.value,
                    "step_id": step_id,
                    "ifc_type": ifc_type,
                    "global_id": guid,
                    "name": name,
                },
            )
        except Exception:
            self._json(400, {"error": "Invalid IFC selection"})

    def _static(self, request_path: str) -> None:
        path = (DIST_DIR / request_path.lstrip("/")).resolve()
        if not path.is_relative_to(DIST_DIR.resolve()) or not path.is_file():
            self.send_error(404)
            return
        self._file(
            path,
            mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            immutable=path.parent == (DIST_DIR / "assets").resolve(),
        )

    def _file(self, path: Path, content_type: str, *, immutable: bool = False) -> None:
        try:
            with path.open("rb") as source:
                size = os.fstat(source.fileno()).st_size
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(size))
                self.send_header(
                    "Cache-Control",
                    "public, max-age=31536000, immutable" if immutable else "no-store",
                )
                self.end_headers()
                shutil.copyfileobj(source, self.wfile, length=256 * 1024)
        except FileNotFoundError:
            self.send_error(503, "Viewer file unavailable")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _json(self, status: int, payload: dict) -> None:
        content = json.dumps(payload, ensure_ascii=False).encode()
        self._write_response(status, content, "application/json")

    def _write_response(self, status: int, content: bytes, content_type: str) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def log_message(self, format: str, *args) -> None:
        return


def start_viewer_server(db_path: Path) -> str:
    server = ViewerServer(("127.0.0.1", 0), db_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _SERVERS.append(server)
    return f"http://127.0.0.1:{server.server_port}"


def stop_servers() -> None:
    for server in _SERVERS:
        server.shutdown()
        server.server_close()
    _SERVERS.clear()


atexit.register(stop_servers)
