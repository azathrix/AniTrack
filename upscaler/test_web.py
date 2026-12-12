import os
import socket
import time

import pytest
from fastapi.testclient import TestClient

from upscaler import engine, server
from upscaler.runtime import InstanceLock, Settings, ensure_token
from upscaler.web import create_app


@pytest.fixture
def panel(tmp_path, monkeypatch):
    for name in ("PATH", "UPSCALER_DATA", "UPSCALER_TOKEN", "UPSCALER_ENGINE", "UPSCALER_MODELS", "UPSCALER_GPU", "UPSCALER_PERFORMANCE"):
        if name in os.environ:
            monkeypatch.setenv(name, os.environ[name])
        else:
            monkeypatch.delenv(name, raising=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    Settings(host="127.0.0.1", port=port).save(tmp_path)
    monkeypatch.setattr(server, "ROOT", tmp_path / "data/upscaler/tasks")
    monkeypatch.setattr(engine, "readiness", lambda: {"ready": True, "engine": "test"})
    app = create_app(tmp_path, auto_start=False)
    with TestClient(app, base_url="http://127.0.0.1:8092") as client:
        client.headers["X-Node-Control"] = "1"
        yield client, tmp_path, app


def test_local_origin_host_and_header_guards(panel):
    client, root, _app = panel
    response = client.get("/")
    assert response.status_code == 200
    assert "超分节点" in response.text
    assert ensure_token(root) not in response.text
    assert client.get("/api/token").json()["token"] == ensure_token(root)
    assert client.get("/api/token", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/token", headers={"Host": "evil.example:8092"}).status_code == 403
    assert client.post("/api/stop", headers={"X-Node-Control": ""}).status_code == 403
    assert client.get("/api/tasks/not-an-id/log").status_code == 400


def test_settings_validation_persistence_and_running_lock(panel):
    client, root, app = panel
    assert client.put("/api/settings", json={"batch_frames": 1000}).status_code == 422
    assert client.put("/api/settings", json={"tile_size": 257}).status_code == 422
    assert client.put("/api/settings", json={"quality": 30.5}).status_code == 422
    assert client.put("/api/settings", json={"encoder": "injected-args"}).status_code == 422
    assert client.put("/api/settings", json={"model": "../../untrusted-model"}).status_code == 422
    assert client.put("/api/settings", json={"port": 8092}).status_code == 422
    assert client.put("/api/settings", json={"batch_frames": 192, "quality": 20, "model": "realesrgan-x4plus-anime"}).status_code == 200
    assert Settings.load(root).batch_frames == 192
    assert Settings.load(root).quality == 20
    assert Settings.load(root).model == "realesrgan-x4plus-anime"
    assert client.get("/api/settings").json()["settings"]["model"] == "realesrgan-x4plus-anime"
    assert client.post("/api/start").status_code == 200
    deadline = time.monotonic() + 5
    while app.state.node.state == "starting" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert app.state.node.state == "running", app.state.node.error
    assert client.put("/api/settings", json={"batch_frames": 48}).status_code == 409
    assert client.put("/api/settings", json={"model": "realesr-animevideov3"}).status_code == 409
    assert client.get("/api/status").json()["alive"]
    assert client.post("/api/stop").status_code == 200
    deadline = time.monotonic() + 5
    while app.state.node.alive and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not app.state.node.alive
    assert client.put("/api/settings", json={"model": "realesr-animevideov3"}).status_code == 200
    assert Settings.load(root).model == "realesr-animevideov3"


def test_task_log_tail_and_credential_redaction(panel):
    client, root, _app = panel
    path = root / "data/upscaler/tasks" / ("a" * 32) / "engine.log"
    path.parent.mkdir(parents=True)
    path.write_text("x" * 25000 + "\n" + ensure_token(root), "utf-8")
    result = client.get(f"/api/tasks/{'a' * 32}/log").json()["text"]
    assert len(result) <= 20000
    assert ensure_token(root) not in result


def test_existing_independent_node_is_monitored_without_interruption(panel):
    client, root, _app = panel
    with InstanceLock(root / "data/upscaler/node.lock"):
        status = client.get("/api/status").json()
        assert status["external"] and status["state"] == "external"
        assert client.post("/api/start").status_code == 409
        assert client.post("/api/stop").status_code == 409
        assert client.put("/api/settings", json={"quality": 20}).status_code == 409
    assert client.get("/api/status").json()["state"] == "stopped"


def test_panel_cancels_stopped_task_without_starting_node(panel):
    client, root, app = panel
    identity = "b" * 32
    server.write(identity, {"state": "queued", "height": 1080})
    folder = root / "data/upscaler/tasks" / identity
    (folder / "input.mp4").write_bytes(b"orphan copy")
    assert client.post(f"/api/tasks/{identity}/cancel", headers={"X-Node-Control": ""}).status_code == 403
    assert client.post("/api/tasks/not-an-id/cancel").status_code == 400
    assert client.post(f"/api/tasks/{identity}/cancel").status_code == 200
    assert not app.state.node.alive
    assert not (folder / "input.mp4").exists()
    assert server.read(identity)["state"] == "cancelled"


def test_panel_forwards_cancel_to_live_node(panel, monkeypatch):
    import threading
    client, root, app = panel
    started = threading.Event()
    released = threading.Event()
    def process(source, target, height, stop, report):
        started.set()
        assert stop.wait(10)
        assert source.exists()
        released.set()
        raise ValueError("cancelled")
    monkeypatch.setattr(server, "process", process)
    identity = "c" * 32
    server.write(identity, {"state": "queued", "height": 1080, "suffix": ".mp4"})
    folder = root / "data/upscaler/tasks" / identity
    (folder / "input.mp4").write_bytes(b"fixture")
    assert client.post("/api/start").status_code == 200
    assert started.wait(5)
    assert client.post(f"/api/tasks/{identity}/cancel").status_code == 200
    assert released.is_set()
    assert server.read(identity)["state"] == "cancelled"
    assert not (folder / "input.mp4").exists()
    assert app.state.node.alive
