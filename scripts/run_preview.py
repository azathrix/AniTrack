"""Start either local preview service with persistent resolver configuration."""
import argparse
import os
import secrets
import sys
from pathlib import Path

import uvicorn

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
parser = argparse.ArgumentParser()
parser.add_argument("service", choices=["api", "resolver"], default="api", nargs="?")
args = parser.parse_args()
config = root / "data" / "preview" / "config"
config.mkdir(parents=True, exist_ok=True)
token_file = config / "resolver.token"
try:
    with token_file.open("x", encoding="utf-8") as output:
        output.write(secrets.token_urlsafe(48))
except FileExistsError:
    pass
token = token_file.read_text(encoding="utf-8").strip()
if os.name == "nt":
    import winreg
    # An already-open desktop app may still inherit PATH from before winget install.
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        try:
            user_path = winreg.QueryValueEx(key, "Path")[0]
        except FileNotFoundError:
            user_path = ""
    os.environ["PATH"] = os.path.expandvars(user_path) + os.pathsep + os.environ.get("PATH", "")
if args.service == "resolver":
    os.environ["RESOLVER_TOKEN"] = token
    if os.name == "nt":
        os.environ.setdefault("RESOLVER_BROWSER_CHANNEL", "msedge")
    uvicorn.run("resolver.server:app", host="127.0.0.1", port=8090)
else:
    os.environ.update(ANITRICK_CONFIG_DIR=str(config), ANITRICK_ALLOWED_ROOTS=str(root / "data" / "preview" / "media"),
        ANITRICK_STATIC_DIR=str(root / "frontend" / "dist"), ANITRICK_RESOLVER_URL="http://127.0.0.1:8090",
        ANITRICK_RESOLVER_TOKEN=token)
    uvicorn.run("app.main:app", host="127.0.0.1", port=8080, workers=1)
