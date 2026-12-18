from __future__ import annotations

import json
from http.client import HTTPConnection
from threading import Thread

import pytest

from bim_multi import viewer_server
from bim_multi.domain import CDEState, Identity, ProjectRole
from bim_multi.preview_channel import PreviewChannel


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "viewer-abcd1234.js").write_bytes(b"script")
    (dist / "index.html").write_bytes(b"page")
    monkeypatch.setattr(viewer_server, "DIST_DIR", dist)
    server = viewer_server.ViewerServer(("127.0.0.1", 0), tmp_path / "test.db")
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    channel = PreviewChannel((7, ProjectRole.PM_BIM.value))
    channel.select_models((("ARC", CDEState.SHARED),))

    def request(url, *, token=True, payload=None):
        conn = HTTPConnection(*server.server_address, timeout=4)
        headers = {"Authorization": f"Bearer {channel.token}"} if token else {}
        try:
            body = json.dumps(payload) if payload else None
            conn.request("POST" if payload else "GET", url, body, headers)
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    try:
        yield request, channel
    finally:
        channel.close()
        server.shutdown()
        server.server_close()
        thread.join()


def test_only_static_assets_are_cacheable(viewer, tmp_path, monkeypatch):
    request, _ = viewer
    path = tmp_path / "ARC.ifc"
    path.write_bytes(b"source")
    data = b"geometry" * 120_000
    path.with_suffix(".frag").write_bytes(data)
    monkeypatch.setattr(viewer_server.projects, "resolve_ifc", lambda *a: ("ARC", path))
    monkeypatch.setattr(type(path), "read_bytes", lambda self: pytest.fail("use streaming"))
    status, headers, content = request("/fragment?project_id=7&kind=ARC&state=Shared")
    assert status == 200 and content == data
    assert int(headers["Content-Length"]) == len(data)
    assert headers["Cache-Control"] == "no-store"
    assert request("/")[1]["Cache-Control"] == "no-store"
    assert "immutable" in request("/assets/viewer-abcd1234.js")[1]["Cache-Control"]
    assert request("/preview?plan=1")[0] == 410


def test_fragment_and_selection_require_active_slots_and_identity(viewer, monkeypatch):
    request, channel = viewer

    def forbidden(*args):
        pytest.fail("out-of-scope requests must never open a model")

    monkeypatch.setattr(viewer_server.projects, "resolve_ifc", forbidden)
    route = "/fragment?project_id=7&kind=ARC&state=Shared"
    assert request(route, token=False)[0] == 403
    for wrong in (
        route.replace("ARC", "STR"),
        route.replace("7", "8"),
        route.replace("Shared", "WIP"),
    ):
        assert request(wrong)[0] == 403
    payload = {
        "project_id": 7,
        "kind": "ARC",
        "state": "Shared",
        "identity": Identity.ARC,
        "step_id": 42,
    }
    assert request("/selection", payload=payload)[0] == 403
    assert channel.allows_model(7, "ARC", CDEState.SHARED, Identity.PROJECT_MANAGER)
    channel.select_models(())
    assert request(route)[0] == 403
    channel.close()
    assert request(route)[0] == 403


def test_large_model_uses_verified_fragment_attributes_and_drops_stale_metadata(
    tmp_path, monkeypatch
):
    path = tmp_path / "ARC.ifc"
    path.write_bytes(b"model")
    fragment = path.with_suffix(".frag")
    fragment.write_bytes(b"version1")
    monkeypatch.setattr(viewer_server, "LARGE_IFC", 1)
    calls = []

    def attributes(source, version):
        calls.append(version)
        return {"schema": "IFC4", "items": {"9": ["IFCWALL", "wall-guid", source.read_text()]}}

    monkeypatch.setattr(viewer_server, "_fragment_items", attributes)
    with viewer_server.ViewerServer(("127.0.0.1", 0), tmp_path / "viewer.db") as server:
        selection = {"step_id": 9, "global_id": "wall-guid"}
        for _ in range(2):
            assert server.selection_info(path, selection) == (9, "IfcWall", "wall-guid", "version1")
        assert len(calls) == 1
        with pytest.raises(ValueError, match="stale"):
            server.selection_info(path, {"step_id": 9, "global_id": "other"})
        replacement = tmp_path / "replacement.frag"
        replacement.write_bytes(b"version2")
        replacement.replace(fragment)
        assert server.selection_info(path, selection)[3] == "version2"
        assert len(calls) == 2
