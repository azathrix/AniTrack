"""Build the standalone client without bundling models, settings or tokens."""
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
subprocess.run([
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
    "--name", "Anitrick-Upscaler-Client", "--distpath", str(root),
    "--workpath", str(root / ".artifacts/upscaler-client-build"),
    "--specpath", str(root / ".artifacts"), "--paths", str(root),
    "--exclude-module", "numpy", "--exclude-module", "PIL",
    str(root / "scripts/run_upscaler_client.pyw"),
], cwd=root, check=True)
