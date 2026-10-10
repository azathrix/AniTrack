import json
import socket
import threading
import time
from dataclasses import replace

import httpx
import pytest

from upscaler import engine, server
from upscaler.controller import NodeController, task_snapshot
from upscaler.runtime import InstanceLock, Settings, ensure_token


def wait_for(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.03)
    raise AssertionError("node transition timed out")


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.fixture
def node(tmp_path, monkeypatch):
    for name in ("PATH", "UPSCALER_DATA", "UPSCALER_TOKEN", "UPSCALER_ENGINE", "UPSCALER_MODELS", "UPSCALER_GPU", "UPSCALER_PERFORMANCE"):
        import os
        if name in os.environ:
            monkeypatch.setenv(name, os.environ[name])
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server, "ROOT", tmp_path / "data/upscaler/tasks")
    monkeypatch.setattr(engine, "readiness", lambda: {"ready": True, "engine": "test-engine", "error": ""})
    monkeypatch.setattr(server, "readiness", engine.readiness)
    controller = NodeController(tmp_path)
    settings = Settings(host="127.0.0.1", port=free_port()).validate(tmp_path)
    yield controller, settings
    controller.stop()
    if controller.thread:
        controller.thread.join(10)
    assert not controller.alive
    assert not server.BUSY


def test_settings_and_existing_token_survive_restart(tmp_path):
    settings = Settings(port=18091, gpu="1", auto_start=True).validate(tmp_path)
    token = ensure_token(tmp_path)
    settings.save(tmp_path)
    assert Settings.load(tmp_path) == settings
    assert ensure_token(tmp_path) == token
    assert token not in (tmp_path / "data/upscaler/desktop.json").read_text("utf-8")
    for port in (0, 65536, "oops"):
        with pytest.raises(ValueError):
            replace(settings, port=port).validate(tmp_path)


def test_exclusive_lock_prevents_two_nodes_using_same_tasks(tmp_path):
    path = tmp_path / "node.lock"
    with InstanceLock(path), pytest.raises(RuntimeError):
        InstanceLock(path).acquire()
    with InstanceLock(path):
        pass


def test_real_http_start_stop_restart_and_authentication(node):
    controller, settings = node
    token = ensure_token(controller.root)
    for _ in range(2):
        controller.start(settings)
        wait_for(lambda: controller.state in {"running", "error"})
        assert controller.state == "running", controller.error
        with httpx.Client(base_url=f"http://127.0.0.1:{settings.port}", trust_env=False) as client:
            assert client.get("/health").status_code == 401
            assert client.get("/health", headers={"Authorization": "Bearer " + token}).json()["ready"]
        controller.stop()
        wait_for(lambda: not controller.alive)
        assert controller.state == "stopped", controller.error


def test_stop_during_start_does_not_leave_service_running(node):
    controller, settings = node
    controller.start(settings)
    controller.stop()
    wait_for(lambda: not controller.alive)
    assert controller.state == "stopped", controller.error


def test_busy_port_produces_actionable_error_without_killing_owner(node):
    controller, settings = node
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", settings.port))
        listener.listen()
        controller.start(settings)
        wait_for(lambda: not controller.alive)
        assert controller.state == "error"
        assert controller.error
        assert listener.getsockname()[1] == settings.port


def test_stop_preserves_running_video_for_next_start(node, monkeypatch):
    controller, settings = node
    started = threading.Event()

    def fake_process(source, target, height, stop, report):
        started.set()
        assert stop.wait(5)
        raise ValueError("已取消")

    monkeypatch.setattr(server, "process", fake_process)
    identity = "f" * 32
    server.write(identity, {"state": "queued", "height": 1080, "suffix": ".mp4", "progress": 0})
    source = server.ROOT / identity / "input.mp4"
    source.write_bytes(b"original-video")
    controller.start(settings)
    assert started.wait(5)
    controller.stop()
    wait_for(lambda: not controller.alive)
    state = server.read(identity)
    assert state["state"] == "queued"
    assert state["progress"] == 0
    assert source.read_bytes() == b"original-video"
    assert task_snapshot(controller.root)[0]["id"] == identity


def test_task_list_tolerates_corrupt_state_and_sorts_active_first(tmp_path):
    folder = tmp_path / "data/upscaler/tasks"
    for index, state in enumerate(("failed", "queued", "running")):
        path = folder / (str(index) * 32) / "state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"state": state}), "utf-8")
    bad = folder / ("a" * 32) / "state.json"
    bad.parent.mkdir()
    bad.write_text("{", "utf-8")
    assert [task["state"] for task in task_snapshot(tmp_path)] == ["running", "queued", "failed"]
