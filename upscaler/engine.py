"""Bounded batches of frames: no full-episode PNG extraction on disk."""
import hashlib
import json
import math
import os
import shutil
import subprocess
from collections import Counter
from fractions import Fraction
from pathlib import Path

from .pipeline import ProcessGroup, run_frames
from .runtime import MODEL_NAMES

SUBPROCESS_OPTIONS = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def probe(path):
    data = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True, check=True, timeout=60, **SUBPROCESS_OPTIONS)
    return json.loads(data.stdout)


def readiness(model=None):
    executable = os.environ.get("UPSCALER_ENGINE", "realesrgan-ncnn-vulkan")
    models = Path(os.environ.get("UPSCALER_MODELS", str(Path(executable).parent / "models")))
    missing = [name for name in ("ffmpeg", "ffprobe", executable) if not shutil.which(name)]
    model = model or json.loads(os.environ.get("UPSCALER_PERFORMANCE", "{}")).get("model", "realesr-animevideov3")
    if model not in MODEL_NAMES:
        return {"ready": False, "engine": "Real-ESRGAN", "error": "不支持的超分模型，请重新选择"}
    names = [f"{model}-x{scale}" for scale in (2, 3, 4)] if model == "realesr-animevideov3" else [model]
    for name in names:
        for suffix in ("param", "bin"):
            if not (models / f"{name}.{suffix}").is_file():
                missing.append(f"{name}.{suffix}")
    return {"ready": not missing, "engine": MODEL_NAMES[model], "model": model,
        "error": "缺少：" + "、".join(missing) if missing else ""}


def process(source: Path, target: Path, height: int, stop, report, model=None):
    ready = readiness(model) if model else readiness()
    if not ready["ready"]:
        raise ValueError(ready["error"])
    info = probe(source)
    videos = [s for s in info["streams"] if s["codec_type"] == "video"]
    if len(videos) != 1:
        raise ValueError("当前只支持单视频轨文件")
    video = videos[0]
    if video.get("color_transfer") in {"smpte2084", "arib-std-b67"} or "10" in video.get("pix_fmt", ""):
        raise ValueError("当前动画模型仅处理 8-bit SDR，HDR/10-bit 原片保持不变")
    if video.get("sample_aspect_ratio", "1:1") not in {"1:1", "N/A"}:
        raise ValueError("暂不支持非方形像素视频")
    width, original_height = video["width"], video["height"]
    scale = max(2, math.ceil(height / original_height))
    if scale > 4 or height <= original_height:
        raise ValueError("请选择高于原片且不超过 4 倍的目标高度")
    fps = Fraction(video.get("avg_frame_rate", "0/1"))
    real_fps = Fraction(video.get("r_frame_rate", "0/1"))
    if fps <= 0 or fps > 120 or abs(float(real_fps - fps)) > 0.01:
        raise ValueError("当前仅支持恒定帧率视频，变帧率原片保持不变")
    duration = float(info["format"]["duration"])
    if any(abs(float(s.get("start_time", 0))) > 0.1 for s in info["streams"] if s["codec_type"] in {"video", "audio"}):
        raise ValueError("原片音视频起始时间有偏移，暂不自动重封装")
    output_width = round(width * height / original_height / 2) * 2
    with ProcessGroup(stop) as group:
        with (target.parent / "engine.log").open("wb") as log:
            metrics = run_frames(source, target, width, original_height, height, output_width, scale,
                fps, duration, group, log, report, **({"model": model} if model else {}))
        result = probe(target)
        def tracks(data):
            return Counter(s["codec_type"] for s in data["streams"] if s["codec_type"] in {"audio", "subtitle", "attachment"})
        if tracks(info) != tracks(result) or abs(float(result["format"]["duration"]) - duration) > max(0.5, duration * 0.001):
            raise ValueError("超分结果时长或音轨校验失败")
        # Full decode before the NAS is allowed to replace the original.
        report(0.99, "校验完整视频", {**metrics, "stage": "校验", "eta_seconds": None})
        with (target.parent / "engine.log").open("ab") as log:
            check = group.spawn(["ffmpeg", "-v", "error", "-xerror", "-i", str(target), "-map", "0:v:0",
                "-f", "null", "-"], stdout=subprocess.DEVNULL, stderr=log)
            if check.wait() or stop.is_set():
                raise ValueError("超分结果解码校验失败或任务已取消")
