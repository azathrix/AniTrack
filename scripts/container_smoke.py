"""CI smoke test against the real container, including a persistent restart."""
import http.client
import http.cookiejar
import json
import subprocess
import time
import urllib.error
import urllib.request

base = "http://127.0.0.1:8080"
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def request(path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(base + path, data=body,
        headers={"Content-Type": "application/json", "X-Anitrick-Request": "1"})
    with opener.open(req, timeout=5) as response:
        return json.load(response)


def healthy():
    for _ in range(30):
        try:
            request("/api/health")
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.RemoteDisconnected):
            time.sleep(2)
    raise RuntimeError("Container did not become healthy")


healthy()
request("/api/v1/auth/setup", {"username": "ci-admin", "password": "temporary-ci-password"})
library = request("/api/v1/libraries", {"name": "CI 媒体库", "path": "/data", "kind": "tv"})
request(f"/api/v1/libraries/{library['id']}/scan", {})
request("/api/v1/system/backup", {})
subprocess.run(["docker", "restart", "anitrick-ci"], check=True)
healthy()
assert request("/api/v1/auth/status")["authenticated"]
assert request("/api/v1/libraries")[0]["id"] == library["id"]
with opener.open(base + "/") as response:
    assert b"<div id=\"root\">" in response.read()
print("Container health, frontend, session, database and persistent restart passed.")
