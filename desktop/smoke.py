"""Run the packaged client without showing a window or using existing settings."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

exe = Path(__file__).resolve().parents[1] / ".artifacts/release/win-unpacked/AniTrack.exe"
with tempfile.TemporaryDirectory(prefix="anitrack-test-") as tmp:
    base = Path(tmp)
    result = subprocess.run([exe], timeout=110, env={**os.environ, "ANITRACK_SMOKE_DIR": tmp},
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if not (base / "smoke.json").exists():
        for log in [base / "failure.txt", base / "config/service.log"]:
            if log.exists():
                print(log.read_text("utf-8", errors="replace")[-1800:])
        raise SystemExit("Desktop startup failed")
    data = json.loads((base / "smoke.json").read_text())
    print(data)
    assert result.returncode == 0 and data["denied"] == 403
    assert data["auth"]["authenticated"] and data["auth"]["desktop"] and not data["login"]
    assert data["account"] == 404 and data["crossSite"] == data["blocked"] == 403
    assert data["granted"] == 200 and data["folder"]
    assert data["bridge"] and data["home"] and data["storage"]
