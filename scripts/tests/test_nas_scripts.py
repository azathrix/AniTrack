"""Deployment control-flow tests. Docker is stubbed; no live NAS or daemon is used."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def posix_path(path):
    path = Path(path).resolve()
    return f"/{path.drive[0].lower()}{path.as_posix()[2:]}" if path.drive else str(path)


@pytest.fixture
def deployment(tmp_path):
    shell = os.environ.get("NAS_TEST_SHELL") or shutil.which("sh")
    if not shell:
        pytest.skip("Set NAS_TEST_SHELL to a POSIX shell")
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/deploy-nas.sh", project / "scripts/deploy-nas.sh")
    shutil.copyfile(ROOT / "compose.yml", project / "compose.yml")
    media, data, tools = tmp_path / "media library", tmp_path / "config", tmp_path / "bin"
    media.mkdir()
    (media / "episode.mkv").write_bytes(b"keep-original-media")
    data.mkdir()
    (data / "anitrick.db").write_bytes(b"keep-existing-database")
    tools.mkdir()
    log = tmp_path / "docker.log"
    stubs = {
        "id": "#!/bin/sh\nprintf '1000\\n'\n",
        "hostname": "#!/bin/sh\nprintf 'nas-test\\n'\n",
        "openssl": '#!/bin/sh\nexec "$NAS_TEST_PYTHON" -c "import secrets; print(secrets.token_hex(32))"\n',
        "docker": """#!/bin/sh
printf '%s|%s|%s|%s|%s\n' "$*" "$PORT" "$CONFIG_PATH" "$MEDIA_PATH" "$COMPOSE_PROFILES" >> "$NAS_TEST_LOG"
case "$1" in
  info) exit 0;;
  inspect) printf '%s\n' "${NAS_TEST_HEALTH:-healthy}"; exit 0;;
  compose)
    shift
    while [ "$#" -gt 0 ]; do
      case "$1" in --project-directory|--env-file|-p|-f) shift 2;; *) break;; esac
    done
    case "$1" in
      run) [ "${NAS_TEST_DENY:-0}" = 0 ] || exit 13;;
      ps) printf '%s-container\n' "$3";;
      build) [ "${NAS_TEST_BUILD_FAIL:-0}" = 0 ] || exit 14;;
      pull) [ "${NAS_TEST_PULL_FAIL:-0}" = 0 ] || exit 15;;
    esac;;
  *) exit 1;;
esac
""",
    }
    for name, text in stubs.items():
        path = tools / name
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(0o755)
    env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"], "NAS_TEST_LOG": posix_path(log),
           "SUDO_UID": "1000", "SUDO_GID": "1000", "NAS_TEST_PYTHON": posix_path(sys.executable)}

    def run(*args, **overrides):
        return subprocess.run([shell, str(project / "scripts/deploy-nas.sh"), *args], cwd=tmp_path,
            env={**env, **overrides}, capture_output=True, text=True, encoding="utf-8", timeout=20)

    return project, media, data, log, run


def test_deploy_defaults_retains_settings_and_checks_before_start(deployment):
    project, media, data, log, run = deployment
    result = run("--media", posix_path(media), "--data", posix_path(data))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "http://nas-test:9527" in result.stdout
    first = (project / ".env.nas").read_text()
    assert "PORT='9527'" in first and "MEDIA_CONTAINER_PATH='/media'" in first
    assert "COMPOSE_PROFILES='browser'" in first and "RESOLVER_URL='http://resolver:8090'" in first
    token = next(line for line in first.splitlines() if line.startswith("RESOLVER_TOKEN="))
    assert len(token.split("'", 2)[1]) == 64
    assert token.split("'", 2)[1] not in result.stdout
    assert run().returncode == 0
    assert (project / ".env.nas").read_text() == first
    assert run("--port", "19527", "--without-browser").returncode == 0
    changed = (project / ".env.nas").read_text()
    assert "PORT='19527'" in changed and "COMPOSE_PROFILES=''" in changed and token in changed
    trace = log.read_text()
    assert trace.index(" build|") < trace.index(" run --rm") < trace.index(" up -d --no-build|")
    assert str(media.name) in trace
    assert (media / "episode.mkv").read_bytes() == b"keep-original-media"
    assert (data / "anitrick.db").read_bytes() == b"keep-existing-database"


@pytest.mark.parametrize("failure", ["NAS_TEST_DENY", "NAS_TEST_BUILD_FAIL"])
def test_deploy_does_not_start_after_build_or_permissions_fail(deployment, failure):
    _, media, data, log, run = deployment
    result = run("--media", posix_path(media), "--data", posix_path(data), **{failure: "1"})
    assert result.returncode == (13 if failure == "NAS_TEST_DENY" else 14), result.stdout + result.stderr
    assert " up -d" not in log.read_text()
    assert (media / "episode.mkv").read_bytes() == b"keep-original-media"
    assert (data / "anitrick.db").read_bytes() == b"keep-existing-database"


def test_deploy_rejects_bad_input_and_unhealthy_container(deployment):
    _, media, data, log, run = deployment
    assert run("--port", "65536").returncode != 0
    assert run("--media").returncode != 0
    assert run("--media", "relative/path").returncode != 0
    assert not log.exists()
    result = run("--media", posix_path(media), "--data", posix_path(data), NAS_TEST_HEALTH="unhealthy")
    assert result.returncode != 0 and "did not become healthy" in result.stderr
    assert " logs --tail=60" in log.read_text()


@pytest.mark.parametrize("launcher", ["powershell", "batch"])
def test_upload_copies_source_preserves_nas_data_and_supports_preview(tmp_path, monkeypatch, launcher):
    powershell = os.environ.get("NAS_TEST_POWERSHELL") or shutil.which("powershell") or shutil.which("pwsh")
    if not powershell or os.name != "nt":
        pytest.skip("Windows upload script")
    monkeypatch.setenv("PSExecutionPolicyPreference", "Restricted")
    project, target = tmp_path / "source folder", tmp_path / "share folder" / "anitrack"
    (project / "scripts").mkdir(parents=True)
    (project / "frontend/public").mkdir(parents=True)
    (project / "data").mkdir()
    target.mkdir(parents=True)
    (target / "data").mkdir()
    shutil.copyfile(ROOT / "scripts/upload-nas.ps1", project / "scripts/upload-nas.ps1")
    shutil.copyfile(ROOT / "scripts/upload-nas.bat", project / "scripts/upload-nas.bat")
    shutil.copyfile(ROOT / ".gitignore", project / ".gitignore")
    (project / "frontend/public/icon.png").write_bytes(b"new-icon")
    (project / "frontend/public/封面.png").write_bytes(b"unicode-filename")
    (project / "data/anitrick.db").write_bytes(b"local-database")
    (project / ".env.nas").write_text("local-secret")
    (target / ".env.nas").write_text("keep-nas-settings")
    (target / "data/anitrick.db").write_bytes(b"keep-nas-database")
    subprocess.run(["git", "init", "-q", str(project)], check=True)

    def run(*args):
        command = [str(project / "scripts/upload-nas.bat")] if launcher == "batch" else [
            powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(project / "scripts/upload-nas.ps1")]
        return subprocess.run([*command, "-Destination", str(target), *args], cwd=tmp_path,
            capture_output=True, text=True, timeout=30)

    assert run("-WhatIf").returncode == 0
    assert not (target / "frontend").exists()
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "frontend/public/icon.png").read_bytes() == b"new-icon"
    assert (target / "frontend/public/封面.png").read_bytes() == b"unicode-filename"
    assert (target / ".env.nas").read_text() == "keep-nas-settings"
    assert (target / "data/anitrick.db").read_bytes() == b"keep-nas-database"
    assert not (target / ".git").exists()
    assert "Uploaded 0 changed files" in run().stdout
    assert os.environ["PSExecutionPolicyPreference"] == "Restricted"
    # The uploaded copy is for deployment, not another upload source.
    for destination, message in [(target, "not from the NAS share"),
                                 (tmp_path / "other share", "not the source Git repository")]:
        result = subprocess.run([
            powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(target / "scripts/upload-nas.ps1"), "-Destination", str(destination),
        ], cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0
        assert message in result.stderr
        assert "fatal: not a git repository" not in result.stderr
    assert (target / "data/anitrick.db").read_bytes() == b"keep-nas-database"


def test_image_deployment_pulls_and_retains_mode(deployment):
    project, media, data, log, run = deployment
    args = ("--media", posix_path(media), "--data", posix_path(data), "--image", "ghcr.io/example/anitrack:abc123")
    assert run(*args).returncode != 0  # Browser image must be explicit.
    assert not (project / ".env.nas").exists()
    result = run(*args, "--resolver-image", "ghcr.io/example/anitrack-resolver:abc123")
    assert result.returncode == 0, result.stderr
    trace = log.read_text()
    assert " build|" not in trace
    assert trace.index(" pull anitrick|") < trace.index(" pull resolver|") < trace.index(" run --rm") < trace.index(" up -d --no-build|")
    assert "DEPLOY_MODE='pull'" in (project / ".env.nas").read_text()
    assert run().returncode == 0
    assert " build|" not in log.read_text()
    assert run("--build").returncode == 0
    assert "APP_IMAGE='anitrack:local'" in (project / ".env.nas").read_text()


def test_pull_failure_preserves_running_service(deployment):
    _, media, data, log, run = deployment
    result = run("--media", posix_path(media), "--data", posix_path(data), "--image", "ghcr.io/example/anitrack:abc123",
                 "--without-browser", NAS_TEST_PULL_FAIL="1")
    assert result.returncode == 15
    assert " up -d" not in log.read_text() and " run --rm" not in log.read_text()
    assert (media / "episode.mkv").read_bytes() == b"keep-original-media"
