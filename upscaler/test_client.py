import hashlib
import time
from pathlib import Path

import httpx
import pytest

from upscaler.client import (
    ClientError,
    ClientQueue,
    NodeAPI,
    normalize_url,
    protect_token,
)

TOKEN = "client-test-token-24-characters"


class FakeNode:
    def __init__(self):
        self.tasks = {}
        self.uploads = []
        self.deletes = []
        self.downloads = 0
        self.output = b"upscaled-video-fixture" * 128
        self.mode = "completed"
        self.bad_hash = False
        self.delete_error = False
        self.disconnect_upload = False

    def handle(self, request):
        if request.headers.get("Authorization") != "Bearer " + TOKEN:
            return httpx.Response(401, json={"detail": "bad token"})
        parts = request.url.path.strip("/").split("/")
        if parts == ["health"]:
            return httpx.Response(200, json={"ready": True, "engine": "Real-ESRGAN Anime 6B"})
        identity = parts[1]
        if request.method == "PUT":
            data = request.read()
            assert hashlib.sha256(data).hexdigest() == request.url.params["sha256"]
            self.uploads.append(identity)
            self.tasks[identity] = {"state": self.mode, "height": int(request.url.params["height"]),
                "suffix": request.url.params["suffix"], "source_hash": request.url.params["sha256"],
                "sha256": "0" * 64 if self.bad_hash else hashlib.sha256(self.output).hexdigest(),
                "size": len(self.output), "progress": 0.4, "error": "模拟引擎失败"}
            if self.disconnect_upload:
                self.disconnect_upload = False
                raise httpx.ReadError("response lost after accepted upload")
            return httpx.Response(200, json=self.tasks[identity])
        if request.method == "DELETE":
            self.deletes.append(identity)
            if self.delete_error:
                return httpx.Response(503, json={"detail": "temporarily offline"})
            self.tasks.pop(identity, None)
            return httpx.Response(200, json={"ok": True})
        if identity not in self.tasks:
            return httpx.Response(404, json={"detail": "not found"})
        if len(parts) == 3:
            self.downloads += 1
            return httpx.Response(200, content=self.output)
        return httpx.Response(200, json=self.tasks[identity])


@pytest.fixture
def setup(tmp_path):
    node = FakeNode()
    manager = ClientQueue(tmp_path / "settings", api_factory=lambda url, token: NodeAPI(url, token,
        transport=httpx.MockTransport(node.handle)), poll_seconds=0.01, retry_seconds=0.01)
    source = tmp_path / "输入视频.mp4"
    source.write_bytes(b"original video")
    identity = manager.add([source], tmp_path / "输出", 1080, "http://test:8091", TOKEN)[0]
    yield manager, node, source, identity
    manager.close()
    if manager.thread:
        manager.thread.join(3)
        assert not manager.thread.is_alive()


def wait_job(manager, state, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = manager.snapshot()["jobs"][0]
        if job["state"] == state and manager.active is None:
            return job
        time.sleep(0.01)
    pytest.fail(str(manager.snapshot()))


def test_upload_save_verify_cleanup_preserves_original_and_secret(setup):
    manager, node, source, identity = setup
    manager.start()
    job = wait_job(manager, "completed")
    assert Path(job["destination"]).read_bytes() == node.output
    assert source.read_bytes() == b"original video"
    assert node.uploads == [identity]
    assert node.deletes == [identity]
    assert not node.tasks
    assert TOKEN not in manager.path.read_text("utf-8")
    assert protect_token(job["token"], decrypt=True) == TOKEN


def test_corrupted_download_is_not_published_and_can_retry_without_upload(setup):
    manager, node, source, identity = setup
    node.bad_hash = True
    manager.start()
    job = wait_job(manager, "error")
    assert "校验失败" in job["message"]
    assert not Path(job["destination"]).exists()
    assert not list(Path(job["destination"]).parent.glob("*.part"))
    assert identity in node.tasks
    node.tasks[identity]["sha256"] = hashlib.sha256(node.output).hexdigest()
    manager.retry({identity})
    wait_job(manager, "completed")
    assert node.uploads == [identity]
    assert source.read_bytes() == b"original video"


def test_existing_destination_is_never_overwritten(setup):
    manager, node, source, _identity = setup
    destination = Path(manager.snapshot()["jobs"][0]["destination"])
    destination.write_bytes(b"existing user file")
    manager.start()
    job = wait_job(manager, "error")
    assert "已存在" in job["message"]
    assert destination.read_bytes() == b"existing user file"
    assert source.read_bytes() == b"original video"
    assert not node.deletes


def test_lost_upload_response_resumes_same_remote_id(setup):
    manager, node, _source, identity = setup
    node.disconnect_upload = True
    manager.start()
    wait_job(manager, "completed")
    assert node.uploads == [identity]


def test_restart_resumes_remote_job_without_local_source(setup):
    manager, node, source, identity = setup
    job = manager.data["jobs"][0]
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    node.tasks[identity] = {"state": "completed", "source_hash": digest, "height": 1080,
        "suffix": ".mp4", "sha256": hashlib.sha256(node.output).hexdigest(), "size": len(node.output)}
    manager.update(job, source_hash=digest, remote_started=True, state="running")
    source.unlink()
    resumed = ClientQueue(manager.folder, manager.api_factory)
    try:
        resumed.start()
        result = wait_job(resumed, "completed")
        assert Path(result["destination"]).read_bytes() == node.output
        assert not node.uploads
    finally:
        resumed.close()
        resumed.thread.join(3)


def test_cleanup_failure_keeps_verified_file_and_retry_only_cleans(setup):
    manager, node, _source, identity = setup
    node.delete_error = True
    manager.start()
    job = wait_job(manager, "completed")
    assert job["cleanup_pending"]
    assert Path(job["destination"]).is_file()
    node.delete_error = False
    manager.retry({identity})
    job = wait_job(manager, "completed")
    assert not job["cleanup_pending"]
    assert node.downloads == 1


def test_cancel_owns_only_its_remote_task(setup):
    manager, node, source, identity = setup
    node.mode = "running"
    other = "e" * 32
    node.tasks[other] = {"state": "running"}
    manager.start()
    end = time.monotonic() + 3
    while not node.uploads and time.monotonic() < end:
        time.sleep(0.01)
    assert node.uploads
    manager.cancel({identity})
    wait_job(manager, "cancelled")
    assert node.deletes == [identity]
    assert other in node.tasks
    assert source.read_bytes() == b"original video"


def test_cancel_unsubmitted_file_never_contacts_service(setup):
    manager, node, _source, identity = setup
    manager.cancel({identity})
    manager.start()
    wait_job(manager, "cancelled")
    assert not node.deletes and not node.uploads


def test_remote_failure_requires_manual_retry(setup):
    manager, node, _source, identity = setup
    node.mode = "failed"
    manager.start()
    wait_job(manager, "error")
    assert node.uploads == [identity] and not node.deletes
    node.mode = "completed"
    manager.retry({identity})
    wait_job(manager, "completed")
    assert len(node.uploads) == 2
    assert node.uploads[0] != node.uploads[1]


def test_wrong_token_can_be_corrected_for_the_same_server(setup):
    manager, _node, _source, identity = setup
    manager.data["jobs"][0]["token"] = protect_token("wrong-token")
    manager.start()
    job = wait_job(manager, "error")
    assert "令牌" in job["message"]
    manager.retry({identity}, "http://test:8091", TOKEN)
    wait_job(manager, "completed")


def test_server_side_cancel_is_acknowledged_without_automatic_restart(setup):
    manager, node, source, identity = setup
    node.mode = "cancelled"
    manager.start()
    wait_job(manager, "cancelled")
    assert node.uploads == [identity]
    assert node.deletes == [identity]
    assert source.read_bytes() == b"original video"


def test_url_validation_and_web_panel_error():
    assert normalize_url("192.168.1.5:8091/") == "http://192.168.1.5:8091"
    for invalid in ("http://host:bad", "file:///video", "http://user:token@host", "http://host/?token=secret"):
        with pytest.raises((ClientError, ValueError)):
            normalize_url(invalid)
    with NodeAPI("http://localhost:8092", TOKEN, transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text="<html>panel</html>"))) as api, pytest.raises(ClientError, match="8091"):
        api.health()


def test_client_resumes_both_directions(setup, monkeypatch):
    manager, node, source, identity = setup
    handle = node.handle
    job = manager.snapshot()["jobs"][0]
    target = Path(job["destination"])
    target.parent.mkdir(exist_ok=True)
    part = target.with_name(target.name + "." + identity + ".part")
    part.write_bytes(node.output[:11])
    offsets = []
    def resume(request):
        if request.url.path.endswith("/output"):
            offsets.append(request.headers["range"])
            return httpx.Response(206, content=node.output[11:])
        if request.method == "PUT":
            offsets.append(request.url.params["offset"])
            assert request.read() == source.read_bytes()[3:]
            request = httpx.Request("PUT", request.url, headers=request.headers, content=source.read_bytes())
        result = handle(request)
        if result.status_code == 404:
            result.headers["Upload-Offset"] = "3"
        return result
    monkeypatch.setattr(node, "handle", resume)
    manager.start()
    wait_job(manager, "completed")
    assert offsets == ["3", "bytes=11-"]
    assert target.read_bytes() == node.output and not part.exists()
