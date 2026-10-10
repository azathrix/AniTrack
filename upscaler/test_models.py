import json

import pytest

from upscaler import engine
from upscaler.runtime import Settings


def test_old_configuration_retains_original_model(tmp_path):
    path = tmp_path / "data/upscaler/desktop.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"port": 8091, "batch_frames": 384}', encoding="utf-8")
    settings = Settings.load(tmp_path)
    assert settings.model == "realesr-animevideov3"
    assert settings.batch_frames == 384


@pytest.mark.parametrize("model", ["realesr-animevideov3", "realesrgan-x4plus-anime"])
def test_readiness_checks_only_selected_model_files(tmp_path, monkeypatch, model):
    monkeypatch.setenv("UPSCALER_MODELS", str(tmp_path))
    monkeypatch.setenv("UPSCALER_PERFORMANCE", json.dumps({"model": model}))
    monkeypatch.setattr(engine.shutil, "which", lambda name: name)
    names = [f"{model}-x{scale}" for scale in (2, 3, 4)] if model == "realesr-animevideov3" else [model]
    for name in names:
        for suffix in ("param", "bin"):
            (tmp_path / f"{name}.{suffix}").touch()
    assert engine.readiness()["ready"]
    assert engine.readiness()["model"] == model
    missing = tmp_path / f"{names[0]}.bin"
    missing.unlink()
    assert not engine.readiness()["ready"]
    assert missing.name in engine.readiness()["error"]


def test_unknown_model_cannot_report_ready(tmp_path, monkeypatch):
    monkeypatch.setenv("UPSCALER_MODELS", str(tmp_path))
    monkeypatch.setenv("UPSCALER_PERFORMANCE", '{"model": "unknown"}')
    assert not engine.readiness()["ready"]
