import hashlib
import threading

import pytest
from fastapi.testclient import TestClient

from upscaler import server


def test_progress_write_recovers_from_transient_windows_file_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ROOT", tmp_path)
    identity = "d" * 32
    server.write(identity, {"state": "running", "progress": 0})
    replace = server.os.replace
    attempts = []

    def temporarily_locked(source, target):
        attempts.append(target)
        if len(attempts) < 3:
            assert server.read(identity)["progress"] == 0
            raise PermissionError("file is being read")
        replace(source, target)

    monkeypatch.setattr(server.os, "replace", temporarily_locked)
    server.write(identity, {"state": "running", "progress": 0.5})
    assert len(attempts) == 3
    assert server.read(identity)["progress"] == 0.5
    assert not (tmp_path / identity / "state.tmp").exists()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setenv("UPSCALER_TOKEN", "test-node-token-24-characters")
    monkeypatch.setattr(server, "readiness", lambda: {"ready": True})
    async def no_gpu():
        return
    monkeypatch.setattr(server, "runner", no_gpu)
    with TestClient(server.app) as client:
        client.headers["Authorization"] = "Bearer test-node-token-24-characters"
        yield client


def test_node_authorization_and_path_bounds(client):
    assert client.get("/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/tasks/not-an-id").status_code == 400
    assert client.get("/tasks/" + "a" * 32).status_code == 404


def test_upload_integrity_idempotence_and_cleanup(client, tmp_path):
    identity = "b" * 32
    url = f"/tasks/{identity}/input"
    data = b"isolated-video-fixture"
    params = {"height": 1080, "suffix": ".mp4", "sha256": "a" * 64}
    assert client.put(url, params=params, content=data).status_code == 400
    assert not (tmp_path / identity / "state.json").exists()
    params["sha256"] = hashlib.sha256(data).hexdigest()
    assert client.put(url, params=params, content=data).json()["state"] == "queued"
    assert client.put(url, params=params, content=b"ignored-repeated-body").status_code == 200
    assert (tmp_path / identity / "input.mp4").read_bytes() == data
    assert client.put(url, params={**params, "height": 720}, content=data).status_code == 409
    assert client.get(f"/tasks/{identity}/output").status_code == 409
    assert client.delete(f"/tasks/{identity}").status_code == 200
    assert not (tmp_path / identity).exists()


def test_cancel_running_waits_before_deleting(client, tmp_path):
    identity = "c" * 32
    server.write(identity, {"state": "running"})
    stop = threading.Event()
    server.STOPS[identity] = stop
    server.BUSY.add(identity)
    def finish():
        assert stop.wait(3)
        assert (tmp_path / identity).exists()
        server.BUSY.remove(identity)
    thread = threading.Thread(target=finish)
    thread.start()
    assert client.delete(f"/tasks/{identity}").status_code == 200
    thread.join()
    server.STOPS.pop(identity, None)
    assert not (tmp_path / identity).exists()
