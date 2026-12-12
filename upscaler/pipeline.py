"""Bounded three-stage decode / Vulkan / encode pipeline."""
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image

from .runtime import MODEL_NAMES, Settings
from .windows_job import attach_child

OPTIONS = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


class ProcessGroup:
    def __init__(self, stop):
        self.stop = stop
        self.failed = threading.Event()
        self.finished = threading.Event()
        self.lock = threading.Lock()
        self.children = []
        self.watcher = threading.Thread(target=self.watch, daemon=True)

    @property
    def cancelled(self):
        return self.stop.is_set() or self.failed.is_set()

    def spawn(self, command, **kwargs):
        with self.lock:
            if self.cancelled:
                raise ValueError("已停止处理")
            child = subprocess.Popen(command, **kwargs, **OPTIONS)
            self.children.append(child)
            attach_child(child)
        return child

    def kill(self):
        with self.lock:
            for child in self.children:
                if child.poll() is None:
                    child.kill()

    def watch(self):
        while not self.finished.wait(0.1):
            if self.cancelled:
                self.kill()

    def __enter__(self):
        self.watcher.start()
        return self

    def __exit__(self, *args):
        self.kill()
        self.finished.set()
        self.watcher.join()
        for child in self.children:
            child.wait()
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream:
                    try:
                        stream.close()
                    except OSError:
                        pass


def encoder_args(settings):
    encoder = settings.encoder
    if encoder == "auto":
        try:
            test = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=320x240:d=0.1",
                "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True, timeout=10, check=False, **OPTIONS)
            encoder = "h264_nvenc" if test.returncode == 0 else "libx264"
        except (OSError, subprocess.TimeoutExpired):
            encoder = "libx264"
    if encoder == "h264_nvenc":
        return encoder, ["-c:v", encoder, "-preset", "p4", "-rc", "vbr", "-cq", str(settings.quality), "-b:v", "0"]
    return encoder, ["-c:v", encoder, "-preset", settings.cpu_preset, "-crf", str(settings.quality)]


def run_frames(source, target, width, original_height, height, output_width, scale, fps, duration, group, log, report, model=None):
    options = json.loads(os.environ.get("UPSCALER_PERFORMANCE", "{}"))
    if model:
        options["model"] = model
    settings = Settings(**options).validate(target.parent)
    # Anime 6B has native x4 weights; downsample only after inference, never pass it x2/x3.
    if settings.model == "realesrgan-x4plus-anime":
        scale = 4
    encoder_name, codec_args = encoder_args(settings)
    engine = os.environ.get("UPSCALER_ENGINE", "realesrgan-ncnn-vulkan")
    models = os.environ.get("UPSCALER_MODELS", str(Path(engine).parent / "models"))
    work = (target.parent / "frames").resolve()
    if work.parent != target.parent.resolve():
        raise ValueError("缓存目录越界")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    slots = threading.BoundedSemaphore(settings.pipeline_batches)
    prepared, enhanced = queue.Queue(maxsize=1), queue.Queue(maxsize=1)
    errors = queue.Queue()
    stats = {"frames": 0, "total_frames": round(duration * float(fps)), "encoder": encoder_name,
        "model": settings.model, "model_name": MODEL_NAMES[settings.model], "model_scale": scale,
        "decode_seconds": 0.0, "gpu_seconds": 0.0, "encode_seconds": 0.0}
    active = {"解码": False, "超分": False, "编码": False}
    started = time.monotonic()
    batch_bytes = width * original_height * 3 * (1 + scale * scale) * settings.batch_frames
    stats["cache_bound_mb"] = round(batch_bytes * settings.pipeline_batches / 1024 ** 2)

    def put(channel, value):
        while not group.cancelled:
            try:
                channel.put(value, timeout=0.1)
                return
            except queue.Full:
                pass
        raise ValueError("已停止处理")

    def get(channel):
        while not group.cancelled:
            try:
                return channel.get(timeout=0.1)
            except queue.Empty:
                pass
        raise ValueError("已停止处理")

    decoder = group.spawn(["ffmpeg", "-v", "error", "-noautorotate", "-i", str(source), "-map", "0:v:0",
        "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], stdout=subprocess.PIPE, stderr=log)
    encoder = group.spawn(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-video_size", f"{output_width}x{height}", "-framerate", str(fps), "-i", "pipe:0", "-i", str(source),
        "-map", "0:v:0", "-map", "1:a?", "-map", "1:s?", "-map", "1:t?", "-map_metadata", "1", "-map_chapters", "1",
        "-c", "copy", *codec_args, "-pix_fmt", "yuv420p", str(target)], stdin=subprocess.PIPE, stderr=log)

    def prepare():
        number, frame_bytes = 0, width * original_height * 3
        while not group.cancelled:
            if not slots.acquire(timeout=0.1):
                continue
            if shutil.disk_usage(work).free < batch_bytes + 128 * 1024 ** 2:
                raise ValueError("缓存空间不足，请降低批次大小或流水线批次数")
            folder = work / f"{number:06d}"
            inputs, outputs = folder / "in", folder / "out"
            inputs.mkdir(parents=True)
            outputs.mkdir()
            before, count = time.monotonic(), 0
            active["解码"] = True
            for index in range(settings.batch_frames):
                if group.cancelled:
                    return
                raw = decoder.stdout.read(frame_bytes)
                if not raw:
                    break
                if len(raw) != frame_bytes:
                    raise ValueError("解码得到不完整的视频帧")
                # PNG is still lossless; compression level 1 avoids CPU-heavy packing.
                Image.frombytes("RGB", (width, original_height), raw).save(inputs / f"{index:04d}.png", compress_level=1)
                count += 1
            stats["decode_seconds"] += time.monotonic() - before
            active["解码"] = False
            if count:
                put(prepared, (folder, count))
                number += 1
            else:
                shutil.rmtree(folder)
                slots.release()
            if count < settings.batch_frames:
                if decoder.wait(timeout=30):
                    raise ValueError("视频解码失败，请查看引擎日志")
                put(prepared, None)
                return

    def enhance():
        while True:
            batch = get(prepared)
            if batch is None:
                put(enhanced, None)
                return
            folder, count = batch
            command = [engine, "-i", str(folder / "in"), "-o", str(folder / "out"), "-m", models,
                "-n", settings.model, "-s", str(scale), "-f", "png", "-t", str(settings.tile_size),
                "-j", f"{settings.load_threads}:{settings.process_threads}:{settings.save_threads}"]
            if os.environ.get("UPSCALER_GPU"):
                command.extend(["-g", os.environ["UPSCALER_GPU"]])
            active["超分"] = True
            before = time.monotonic()
            child = group.spawn(command, stdout=log, stderr=log)
            code = child.wait()
            stats["gpu_seconds"] += time.monotonic() - before
            active["超分"] = False
            if code:
                raise ValueError("GPU 超分失败。请查看引擎日志；显存不足时降低分块大小或处理线程数。")
            put(enhanced, (folder, count))

    def encode():
        while True:
            batch = get(enhanced)
            if batch is None:
                encoder.stdin.close()
                if encoder.wait(timeout=120):
                    raise ValueError("视频编码失败，请查看引擎日志或切换 CPU 编码器")
                return
            folder, count = batch
            active["编码"] = True
            before = time.monotonic()
            for index in range(count):
                if group.cancelled:
                    return
                with Image.open(folder / "out" / f"{index:04d}.png") as frame:
                    if frame.size != (width * scale, original_height * scale):
                        raise ValueError("AI 引擎输出尺寸异常")
                    image = frame.convert("RGB")
                    if image.size != (output_width, height):
                        image = image.resize((output_width, height), Image.Resampling.LANCZOS)
                    encoder.stdin.write(image.tobytes())
                stats["frames"] += 1
            stats["encode_seconds"] += time.monotonic() - before
            active["编码"] = False
            shutil.rmtree(folder)
            slots.release()

    def guarded(function):
        try:
            function()
        except Exception as exc:  # noqa: BLE001 - propagate every worker failure to the owning thread
            errors.put(exc)
            group.failed.set()

    def progress():
        elapsed = time.monotonic() - started
        rate = stats["frames"] / max(elapsed, 0.001)
        eta = max(0, (stats["total_frames"] - stats["frames"]) / rate) if rate else None
        stage = " / ".join(key for key, value in active.items() if value) or "准备中"
        metrics = {**stats, "fps": round(rate, 2), "eta_seconds": round(eta) if eta is not None else None,
            "elapsed_seconds": round(elapsed, 1), "stage": stage}
        remaining = f" · 预计剩余 {round(eta / 60)} 分钟" if eta is not None else ""
        report(min(0.98, stats["frames"] / max(1, stats["total_frames"])),
            f"{stage} · 已处理 {stats['frames']} 帧 · {rate:.1f} fps{remaining}", metrics)
        return metrics

    threads = [threading.Thread(target=guarded, args=(function,), name=function.__name__)
        for function in (prepare, enhance, encode)]
    try:
        for thread in threads:
            thread.start()
        while any(thread.is_alive() for thread in threads):
            progress()
            if group.cancelled:
                group.kill()
            time.sleep(0.25)
        if not errors.empty():
            raise errors.get()
        if group.stop.is_set():
            raise ValueError("已取消")
        return progress()
    finally:
        if any(thread.is_alive() for thread in threads):
            group.failed.set()
            group.kill()
        for thread in threads:
            thread.join()
        shutil.rmtree(work, ignore_errors=True)
