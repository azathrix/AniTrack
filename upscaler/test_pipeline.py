import os
import shutil
import subprocess
import sys
import threading

import pytest

from upscaler import engine
from upscaler.pipeline import ProcessGroup
from upscaler.runtime import Settings, configure


@pytest.fixture
def video(tmp_path, monkeypatch):
    for name in ("PATH", "UPSCALER_DATA", "UPSCALER_TOKEN", "UPSCALER_ENGINE", "UPSCALER_MODELS", "UPSCALER_GPU", "UPSCALER_PERFORMANCE"):
        if name in os.environ:
            monkeypatch.setenv(name, os.environ[name])
        else:
            monkeypatch.delenv(name, raising=False)
    configure(tmp_path, Settings(batch_frames=24, encoder="libx264", cpu_preset="veryfast"))
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required for pipeline integration")
    source = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=2.1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2.1", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
    # A deterministic fake inference program exercises queue boundaries and frame ordering.
    fake = tmp_path / "fake_gpu.py"
    fake.write_text("import sys\nfrom pathlib import Path\nfrom PIL import Image\na=sys.argv\n"
        "i=Path(a[a.index('-i')+1]); o=Path(a[a.index('-o')+1]); s=int(a[a.index('-s')+1])\n"
        "for p in sorted(i.glob('*.png')):\n with Image.open(p) as im:\n  im.resize((im.width*s,im.height*s)).save(o/p.name)\n", "utf-8")
    original = ProcessGroup.spawn
    children = []

    def spawn(self, command, **kwargs):
        if "-n" in command and any(model in command for model in ("realesr-animevideov3", "realesrgan-x4plus-anime")):
            command = [sys.executable, str(fake), *command[1:]]
        child = original(self, command, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(ProcessGroup, "spawn", spawn)
    monkeypatch.setattr(engine, "readiness", lambda: {"ready": True})
    return source, fake, children


@pytest.mark.parametrize("model", ["realesr-animevideov3", "realesrgan-x4plus-anime"])
@pytest.mark.parametrize("height", [540, 720])
def test_pipeline_preserves_frame_count_audio_and_reports_speed(video, model, height):
    source, _fake, children = video
    configure(source.parent, Settings(batch_frames=24, encoder="libx264", cpu_preset="veryfast", model=model))
    target = source.parent / "output.mp4"
    samples = []
    engine.process(source, target, height, threading.Event(), lambda p, m, metrics=None: samples.append((p, metrics)))
    before, after = engine.probe(source), engine.probe(target)
    assert before["streams"][0]["nb_frames"] == after["streams"][0]["nb_frames"]
    assert after["streams"][0]["height"] == height
    assert after["streams"][0]["width"] == height * 16 // 9
    assert [s["codec_type"] for s in after["streams"]] == ["video", "audio"]
    assert max(m["fps"] for _, m in samples) > 0
    assert all(m["model"] == model for _, m in samples)
    expected_scale = 4 if model == "realesrgan-x4plus-anime" else height // 180
    inference = [child.args for child in children if "-n" in child.args]
    assert inference
    assert all(command[command.index("-n") + 1] == model for command in inference)
    assert all(command[command.index("-s") + 1] == str(expected_scale) for command in inference)
    assert all(m["model_scale"] == expected_scale for _, m in samples)
    assert all(child.poll() is not None for child in children)
    assert not (source.parent / "frames").exists()


def test_pipeline_gpu_failure_releases_blocked_stages(video):
    source, fake, children = video
    fake.write_text("raise SystemExit(2)\n", "utf-8")
    with pytest.raises(ValueError, match="GPU 超分失败"):
        engine.process(source, source.parent / "output.mp4", 720, threading.Event(), lambda *args: None)
    assert all(child.poll() is not None for child in children)
    assert not (source.parent / "frames").exists()
    assert source.exists()


def test_pipeline_cancel_kills_all_children_and_preserves_source(video):
    source, fake, children = video
    original = source.read_bytes()
    fake.write_text("import time\ntime.sleep(30)\n", "utf-8")
    stop = threading.Event()
    def report(progress, message, metrics=None):
        if metrics and metrics["elapsed_seconds"] >= 0.5:
            stop.set()
    with pytest.raises(ValueError):
        engine.process(source, source.parent / "output.mp4", 720, stop, report)
    assert all(child.poll() is not None for child in children)
    assert source.read_bytes() == original
    assert not (source.parent / "frames").exists()
