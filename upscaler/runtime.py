"""Shared configuration and exclusive ownership for CLI and desktop nodes."""
import ipaddress
import json
import os
import secrets
import socket
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

MODEL_NAMES = {
    "realesr-animevideov3": "Real-ESRGAN AnimeVideo-v3",
    "realesrgan-x4plus-anime": "Real-ESRGAN Anime 6B",
}


def project_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def refresh_path(root):
    paths = [str(root / "data/upscaler/bin")]
    if os.name == "nt":
        import winreg
        for hive, key_name in (
            (winreg.HKEY_CURRENT_USER, "Environment"),
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        ):
            try:
                with winreg.OpenKey(hive, key_name) as key:
                    paths.append(os.path.expandvars(winreg.QueryValueEx(key, "Path")[0]))
            except OSError:
                pass
    paths.append(os.environ.get("PATH", ""))
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys(part for group in paths for part in group.split(os.pathsep) if part))


def local_addresses():
    addresses = set()
    try:
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = ipaddress.ip_address(result[4][0])
            if not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified:
                addresses.add(str(ip))
    except OSError:
        pass
    return sorted(addresses)


@dataclass
class Settings:
    host: str = "0.0.0.0"
    port: int = 8091
    engine: str = ""
    gpu: str = ""
    auto_start: bool = False
    batch_frames: int = 96
    pipeline_batches: int = 3
    load_threads: int = 2
    process_threads: int = 2
    save_threads: int = 4
    tile_size: int = 256
    encoder: str = "auto"
    quality: int = 18
    cpu_preset: str = "fast"
    model: str = "realesr-animevideov3"

    def validate(self, root):
        try:
            ipaddress.IPv4Address(self.host)
        except ValueError:
            raise ValueError("监听地址应为 IPv4 地址，例如 0.0.0.0 或台式机局域网 IP") from None
        try:
            self.port = int(self.port)
        except (TypeError, ValueError):
            raise ValueError("端口必须是 1～65535 的整数") from None
        if not 1 <= self.port <= 65535:
            raise ValueError("端口必须是 1～65535 的整数")
        if self.gpu and (not self.gpu.isascii() or not self.gpu.isdecimal()):
            raise ValueError("GPU 编号应为非负整数；留空时自动选择")
        for name, low, high in (("batch_frames", 24, 384), ("pipeline_batches", 2, 4),
                ("load_threads", 1, 8), ("process_threads", 1, 4), ("save_threads", 1, 8), ("quality", 14, 30)):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} 必须是 {low}～{high} 的整数")
        if type(self.tile_size) is not int or self.tile_size not in (0, 64, 128, 256, 512):
            raise ValueError("GPU 分块请选择自动、64、128、256 或 512")
        if self.encoder not in ("auto", "libx264", "h264_nvenc"):
            raise ValueError("编码器请选择自动、CPU H.264 或 NVIDIA H.264")
        if self.cpu_preset not in ("veryfast", "fast", "medium", "slow"):
            raise ValueError("CPU 编码预设不正确")
        if self.model not in MODEL_NAMES:
            raise ValueError("超分模型请选择 AnimeVideo-v3 或 Real-ESRGAN Anime 6B")
        if not self.engine.strip():
            self.engine = str(root / "data/upscaler/bin/realesrgan-ncnn-vulkan.exe")
        self.engine = str(Path(self.engine).expanduser().resolve())
        return self

    @classmethod
    def load(cls, root):
        path = root / "data/upscaler/desktop.json"
        if not path.exists():
            return cls().validate(root)
        data = json.loads(path.read_text("utf-8"))
        return cls(**{key: value for key, value in data.items() if key in cls.__dataclass_fields__}).validate(root)

    def save(self, root):
        self.validate(root)
        path = root / "data/upscaler/desktop.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), "utf-8")
        os.replace(temporary, path)


def ensure_token(root):
    path = root / "data/upscaler/node.token"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as output:
            output.write(secrets.token_urlsafe(48))
    except FileExistsError:
        pass
    token = path.read_text("utf-8").strip()
    if len(token) < 24 or not token.isascii():
        raise ValueError("node.token 需要至少 24 位 ASCII 字符，请检查令牌文件")
    return token


def configure(root, settings):
    settings.validate(root)
    refresh_path(root)
    token = ensure_token(root)
    os.environ.update(
        UPSCALER_DATA=str(root / "data/upscaler/tasks"),
        UPSCALER_TOKEN=token,
        UPSCALER_ENGINE=settings.engine,
        UPSCALER_MODELS=str(Path(settings.engine).parent / "models"),
        UPSCALER_PERFORMANCE=json.dumps(asdict(settings)),
    )
    if settings.gpu:
        os.environ["UPSCALER_GPU"] = settings.gpu
    else:
        os.environ.pop("UPSCALER_GPU", None)
    return token


class InstanceLock:
    """OS releases the lock even when a process crashes; no stale PID deletion."""

    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise RuntimeError("已有节点使用这份任务目录，请先停止原来的节点服务。") from None
        self.file = handle
        return self

    def release(self):
        if self.file:
            self.file.close()
            self.file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *args):
        self.release()
