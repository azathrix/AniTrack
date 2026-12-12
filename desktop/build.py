"""Prepare an isolated Windows service distribution for electron-builder."""
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image

root = Path(__file__).resolve().parents[1]
out = root / ".artifacts"
out.mkdir(exist_ok=True)
icon = out / "anitrack.ico"
Image.open(root / "frontend/public/anitrack-icon.png").convert("RGBA").save(icon, sizes=[
    (x, x) for x in (16, 32, 48, 64, 128, 256)])
subprocess.run([
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--console", "--log-level=WARN",
    "--name=AniTrackService", "--icon", str(icon), "--distpath", str(out / "service"),
    "--workpath", str(out / "service-build"), "--specpath", str(out),
    "--paths", str(root / "backend"), "--paths", str(root),
    "--add-data", f"{root}/backend/app/migrations/*.py:app/migrations",
    "--add-data", f"{root}/backend/app/migrations/versions/*.py:app/migrations/versions",
    "--add-data", f"{root}/backend/app/builtin_rules/*.json:app/builtin_rules",
    "--collect-all", "guessit", "--collect-all", "babelfish", "--collect-all", "rebulk",
    "--collect-submodules", "uvicorn", "--hidden-import", "sqlalchemy.dialects.sqlite",
    "--exclude-module", "pytest", "--exclude-module", "numpy", "--exclude-module", "tkinter",
    "desktop/service.py",
], check=True, cwd=root)
dest = out / "service/AniTrackService"
for name in ("ffmpeg", "ffprobe"):
    binary = Path(shutil.which(name)).resolve()
    shutil.copy2(binary, dest / binary.name)
license_file = next((p for d in (binary.parent.parent, binary.parent) for p in d.glob("LICENSE*") if p.is_file()), None)
if not license_file:
    raise FileNotFoundError("FFmpeg license missing")
shutil.copy2(license_file, dest / "FFmpeg-LICENSE.txt")
(dest / "FFmpeg-source.txt").write_text(
    subprocess.check_output(["ffmpeg", "-version"], text=True) +
    "\nWindows build and source: https://www.gyan.dev/ffmpeg/builds/\nhttps://ffmpeg.org/download.html\n",
    encoding="utf8")
