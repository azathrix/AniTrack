"""Fail release builds if any shipping target points at another version."""
import json
import os
import tomllib
from pathlib import Path

root = Path(__file__).resolve().parents[1]
version = tomllib.loads((root / "backend/pyproject.toml").read_text("utf8"))["project"]["version"]
tag = "v" + version
assert os.environ.get("GITHUB_REF_NAME", tag) == tag
for folder in ("desktop", "frontend"):
    assert json.loads((root / folder / "package.json").read_text("utf8"))["version"] == version
assert json.loads((root / "backend/openapi.json").read_text("utf8"))["info"]["version"] == version
assert f'VERSION = "{version}"' in (root / "backend/app/__init__.py").read_text("utf8")
assert (root / "desktop/compose.yaml").read_text("utf8").count(":" + version + "\n") == 2
assert tag in (root / "site/index.html").read_text("utf8")
print(tag)
