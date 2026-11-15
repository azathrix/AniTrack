"""Build the real frontend with stale configuration and emitted JavaScript files."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("legacy", ["config", "api", "generated_sources"])
def test_build_ignores_legacy_frontend_files(tmp_path, legacy):
    node = shutil.which("node")
    dependencies = ROOT / "frontend/node_modules"
    if not node or not (dependencies / "vite").is_dir():
        pytest.skip("Install frontend dependencies and make Node available to run the build regression")
    project = tmp_path / "frontend"
    project.mkdir()
    for name in ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "tsconfig.json", "vite.config.ts", "playwright.config.ts", "index.html"):
        shutil.copyfile(ROOT / "frontend" / name, project / name)
    for name in ("src", "public", "e2e"):
        shutil.copytree(ROOT / "frontend" / name, project / name)
    subprocess.run([node, "-e", "require('node:fs').symlinkSync(process.argv[1], process.argv[2], 'junction')",
        str(dependencies), str(project / "node_modules")], check=True)
    # NAS uploads preserve old files. Vite's automatic discovery prefers .js over .ts.
    (project / "vite.config.js").write_text("import vue from '@vitejs/plugin-vue';\n"
        "throw new Error('Legacy Vue configuration must not be loaded');\n", encoding="utf-8")
    if legacy == "api":
        (project / "src/api.js").write_text("import axios from 'axios';\n"
            "throw new Error('Legacy API must not be loaded');\n", encoding="utf-8")
    elif legacy == "generated_sources":
        sources = [*project.glob("src/**/*.ts"), *project.glob("src/**/*.tsx")]
        for source in sources:
            for extension in (".js", ".jsx", ".mjs"):
                source.with_suffix(extension).write_text("import 'anitrick-legacy-source-must-not-load';\n", encoding="utf-8")
    # Run the declared lifecycle script with installed tools, without reinstalling shared dependencies.
    script = json.loads((project / "package.json").read_text(encoding="utf-8"))["scripts"]["build"]
    env = {**os.environ, "PATH": str(dependencies / ".bin") + os.pathsep + os.environ["PATH"]}
    result = subprocess.run(script, shell=True, cwd=project, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (project / "dist/index.html").is_file()
    assert list((project / "dist/assets").glob("*.js"))
    assert (project / "vite.config.js").is_file()
