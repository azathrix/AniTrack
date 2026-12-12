import hashlib
import os
import shutil
from pathlib import Path
from uuid import uuid4

from .config import settings


def checked_path(value: str | Path, must_exist=False) -> Path:
    path = Path(value).resolve()
    if not any(path == root or path.is_relative_to(root) for root in settings().roots):
        raise ValueError("目录不在允许的挂载范围内")
    if must_exist and not path.exists():
        raise ValueError("路径不存在")
    return path


def digest(path: Path, report=None) -> str:
    result = hashlib.sha256()
    size, completed = path.stat().st_size, 0
    if report:
        report(0, size)
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            result.update(chunk)
            completed += len(chunk)
            if report:
                report(completed, size)
    return result.hexdigest()


def file_identity(path: Path):
    stat = path.stat()
    return {"device": stat.st_dev, "inode": stat.st_ino, "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns} if stat.st_ino else None


def safe_move(source: Path, target: Path, expected_size: int, expected_mtime: float, *, report=None, on_verified=None):
    source, target = checked_path(source, True), checked_path(target)
    if source == target:
        return
    stat = source.stat()
    if stat.st_size != expected_size or abs(stat.st_mtime - expected_mtime) > 0.01:
        raise ValueError("源文件已变化，请重新预览")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"目标已存在：{target.name}")
    # Creating the target link is atomic and cannot overwrite another file.
    # The organizer journals the inode before this two-step move for recovery.
    if stat.st_ino and stat.st_dev == target.parent.stat().st_dev:
        try:
            if report:
                report("移动文件", 0, 0)
            os.link(source, target)
            source.unlink()
            return
        except OSError as error:
            if target.exists():
                raise error
    if shutil.disk_usage(target.parent).free < expected_size + 16 * 1024 * 1024:
        raise ValueError("目标磁盘可用空间不足")
    partial = target.with_name(target.name + f".{uuid4().hex}.anitrick-part")
    try:
        completed = 0
        if report:
            report("复制文件", 0, expected_size)
        with source.open("rb") as src, partial.open("xb") as dst:
            for chunk in iter(lambda: src.read(4 * 1024 * 1024), b""):
                dst.write(chunk)
                completed += len(chunk)
                if report:
                    report("复制文件", completed, expected_size)
            dst.flush()
            os.fsync(dst.fileno())
        source_hash = digest(source, (lambda done, total: report("校验源文件", done, total)) if report else None)
        target_hash = digest(partial, (lambda done, total: report("校验目标文件", done, total)) if report else None)
        if source_hash != target_hash:
            raise ValueError("复制校验失败，原文件已保留")
        current = source.stat()
        if current.st_size != stat.st_size or current.st_mtime_ns != stat.st_mtime_ns or current.st_ino != stat.st_ino:
            raise ValueError("源文件已变化，原文件已保留")
        # Persist proof of the copied content before publishing or deleting anything.
        if on_verified:
            on_verified(source_hash)
        if report:
            report("移动文件", 0, 0)
        # Exclusive final target reservation prevents overwrite on every platform.
        with target.open("xb"):
            pass
        try:
            os.replace(partial, target)
        except OSError:
            if target.exists() and target.stat().st_size == 0:
                target.unlink()
            raise
        shutil.copystat(source, target)
        source.unlink()
    finally:
        if partial.exists():
            partial.unlink()


def map_remote_path(value: str, mappings: list[dict]) -> Path:
    normalized = value.replace("\\", "/")
    for item in sorted(mappings, key=lambda m: len(m.get("remote", "")), reverse=True):
        prefix = item.get("remote", "").replace("\\", "/").rstrip("/")
        if prefix and (normalized == prefix or normalized.startswith(prefix + "/")):
            return checked_path(Path(item["local"]) / normalized[len(prefix):].lstrip("/"))
    return checked_path(normalized)
