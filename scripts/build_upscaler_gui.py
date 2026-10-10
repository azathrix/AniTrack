"""Build the Windows GUI beside data/upscaler; models and token stay external."""
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
subprocess.run([
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
    "--name", "Anitrick-Upscaler", "--distpath", str(root),
    "--workpath", str(root / ".artifacts/upscaler-build"),
    "--specpath", str(root / ".artifacts"), "--paths", str(root),
    "--hidden-import", "uvicorn.logging", "--hidden-import", "uvicorn.loops.asyncio",
    "--hidden-import", "uvicorn.protocols.http.h11_impl", "--hidden-import", "uvicorn.lifespan.on",
    str(root / "scripts/run_upscaler_gui.pyw"),
], cwd=root, check=True)
