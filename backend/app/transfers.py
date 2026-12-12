import asyncio
import os
import shutil
import time
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from .db import get_setting, session, set_setting
from .download_control import builtin, controlled, stop_state, stopped
from .download_retry import RETRY_DELAYS, TRANSIENT, RetryLater, connection_limit, options, retry_delay, server_delay, wait_to_retry
from .hls_download import FragmentFailure
from .downloaders import adapter
from .media import VIDEO_EXTENSIONS, episode_status, parse_name, probe
from .models import DownloadTask, Downloader, EpisodeMapping, Job, Library, MediaFile, OrganizationPlan, Rule, Work, uid
from .organizer import execute_plan, make_plan
from .paths import checked_path, map_remote_path
from .resources import resource_provider, resolve_media, resource_key
from .schemas import DownloadInput
from .security import decrypt, encrypt


def validate_download(db, data: DownloadInput):
    work = db.get(Work, data.work_id) if data.work_id else None
    if data.work_id and not work:
        raise ValueError("作品不存在")
    if data.library_id and not db.get(Library, data.library_id):
        raise ValueError("媒体库不存在")
    if data.episode_end is not None and (data.episode is None or data.episode_end < data.episode):
        raise ValueError("结束集号不能小于起始集号")
    auto_organize = bool(data.origin != "manual" and work and work.confirmed and data.library_id
        and (work.kind == "movie" or (data.season is not None and data.episode is not None
            and data.episode_end in {None, data.episode})))
    scheme = urlsplit(data.uri).scheme
    if scheme not in {"http", "https", "magnet", "torrent"}:
        raise ValueError("仅支持磁链、种子和 HTTP(S) 地址")
    if any("\r" in str(v) or "\n" in str(v) for pair in data.headers.items() for v in pair):
        raise ValueError("请求头中不能包含换行符")
    if data.downloader_id:
        downloader = db.get(Downloader, data.downloader_id)
        if not downloader or not downloader.enabled:
            raise ValueError("下载器不可用")
    if scheme in {"torrent", "magnet"}:
        if not data.downloader_id:
            raise ValueError("种子或磁链需要选择下载器：qBittorrent、Transmission 或 aria2")
        if data.resource_type != "auto":
            raise ValueError("种子或磁链请选择自动识别资源类型")
    return auto_organize


def recoverable(task):
    return (task.state in {"failed", "cancelled"} and task.progress < 1
        and not task.details.get("file_ids") and (not task.remote_id or task.details.get("detached")))


def reset_source(task):
    """A new source gets separate partial files; never mix or delete the old bytes."""
    previous = {"uri": task.uri, "error": task.error,
        **{k: task.details[k] for k in ("local_path", "attempt_id") if k in task.details}}
    retained = {k: task.details[k] for k in ("origin", "builtin", "auto_organize") if k in task.details}
    task.details = {**retained, "attempt_id": uid(),
        "attempt_history": [*task.details.get("attempt_history", []), previous]}
    task.progress, task.speed, task.eta = 0, 0, None


def enqueue_download(db, data: DownloadInput, *, recover=False):
    auto_organize = validate_download(db, data)
    key = resource_key(data.uri)
    episode_key = f"{data.work_id}:{data.season}:{data.episode}" if data.work_id and data.season is not None and data.episode is not None else None
    movie = bool(data.work_id and db.get(Work, data.work_id).kind == "movie")
    if movie:
        episode_key = f"{data.work_id}:movie"
    existing = db.scalar(select(DownloadTask).where(DownloadTask.resource_key == key))
    if not existing and episode_key:
        existing = db.scalar(select(DownloadTask).where(DownloadTask.episode_key == episode_key))
    if not existing and episode_key and data.origin != "manual":
        # Automated sources retain failed/cancelled history; recovery belongs to
        # the original task instead of creating a new task at every check.
        query = select(DownloadTask).where(DownloadTask.work_id == data.work_id)
        if not movie:
            query = query.where(DownloadTask.season == data.season, DownloadTask.episode == data.episode)
        existing = db.scalar(query)
    if existing and not (recover and recoverable(existing)):
        return existing, False
    if existing:
        assert_download_idle(db, existing.id)
        # A resource belonging to another work must never be reassigned by recovery.
        if existing.work_id != data.work_id:
            return existing, False
    if data.work_id and data.episode is not None:
        status = next((e for e in episode_status(db, data.work_id) if e["season"] == data.season and e["number"] == data.episode), None)
        if status and (status["state"] in {"collected", "downloading"} or (
                status["state"] == "unaired" and not (data.builtin and data.rule_id))):
            raise ValueError("该集已收录、正在下载或尚未播出")
    if existing:
        reset_source(existing)
        task = existing
        task.remote_id, task.cleaned_at, task.state, task.error = "", None, "queued", ""
        task.downloader_id, task.library_id = data.downloader_id, data.library_id
        task.season, task.episode = data.season, data.episode
        task.uri, task.resource_key, task.episode_key, task.title = data.uri, key, episode_key, data.title
    else:
        task = DownloadTask(downloader_id=data.downloader_id, work_id=data.work_id, library_id=data.library_id,
        season=data.season, episode=data.episode, title=data.title, uri=data.uri, resource_key=key, episode_key=episode_key,
        details={})
    task.details = {**task.details, "resource_type": data.resource_type, "headers_secret": encrypt(data.headers), "selected_files": data.selected_files,
                 "rule_id": data.rule_id, "origin": data.origin, "auto_organize": auto_organize,
                 "episode_end": data.episode_end, "builtin": data.builtin}
    if movie:
        reserve_episode(db, task)
    db.add(task)
    db.flush()
    db.add(Job(kind="download", payload={"task_id": task.id}))
    return task, True


def reserve_episode(db, task):
    work = db.get(Work, task.work_id) if task.work_id else None
    if work and work.kind == "movie":
        if db.scalar(select(MediaFile.id).where(MediaFile.work_id == work.id, MediaFile.state != "missing").limit(1)):
            raise ValueError("该电影已经入库")
        # Also cover older active movie tasks created without an episode key.
        if db.scalar(select(DownloadTask.id).where(DownloadTask.work_id == work.id, DownloadTask.id != task.id,
                DownloadTask.state.not_in(["failed", "cancelled"])).limit(1)):
            raise ValueError("该电影已有其他下载任务，请先处理现有任务")
        task.episode_key = f"{work.id}:movie"
        return
    if task.work_id and task.season is not None and task.episode is not None:
        key = f"{task.work_id}:{task.season}:{task.episode}"
        if db.scalar(select(DownloadTask).where(DownloadTask.episode_key == key, DownloadTask.id != task.id)):
            raise ValueError("该集已有其他下载任务，请先处理现有任务")
        status = next((e for e in episode_status(db, task.work_id) if e["season"] == task.season and e["number"] == task.episode), None)
        if status and (status["state"] == "collected" or (status["state"] == "unaired" and not task.details.get("builtin"))):
            raise ValueError("该集已经入库或尚未播出")
        task.episode_key = key


def assert_download_idle(db, task_id):
    if db.scalar(select(Job.id).where(Job.kind == "download", Job.state.in_(["queued", "running"]),
            Job.payload["task_id"].as_string() == task_id)):
        raise ValueError("下载任务仍在停止或执行，请稍后重试")


async def dispatch_download(task_id, report):
    with session() as db:
        internal = builtin(db.get(DownloadTask, task_id))
    if stop_state(task_id):
        return stopped(task_id)
    if internal:
        return await controlled(task_id, lambda: download_with_backup(task_id, report))
    return await _dispatch_download(task_id, report)


class SourceExpired(ValueError):
    pass


async def download_with_backup(task_id, report):
    from .websites import switch_download_source
    try:
        return await _download_with_retries(task_id, report)
    except (RetryLater, SourceExpired) as error:
        if not await switch_download_source(task_id, str(error)):
            raise
    return await _download_with_retries(task_id, report)


async def _download_with_retries(task_id, report):
    token = connection_limit.set(12)
    try:
        policy = options()
        fragment_attempts = {}
        failures = 0
        stalled = 0
        with session() as db:
            high_water = db.get(DownloadTask, task_id).details.get("received_bytes", 0)
        while True:
            if stop_state(task_id):
                return stopped(task_id)
            with session() as db:
                task = db.get(DownloadTask, task_id)
                task.details = {**task.details, "retry_wait": False}
            try:
                return await _dispatch_download(task_id, report, internal=True)
            except (*TRANSIENT, FragmentFailure) as exc:
                fragments = isinstance(exc, FragmentFailure)
                if fragments:
                    for name in exc.errors:
                        fragment_attempts[name] = fragment_attempts.get(name, 0) + 1
                    error = max(exc.errors.values(), key=lambda e: (server_delay(e),
                        isinstance(e, httpx.HTTPStatusError) and e.response.status_code in {429, 503}))
                    attempt = max(fragment_attempts[n] for n in exc.errors) - 1
                    budget = policy.fragment_retries
                else:
                    error = exc
                    attempt, budget = failures, len(RETRY_DELAYS)
                status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                if status in {429, 503}:
                    connection_limit.set(max(1, policy.parallelism() // 2))
                with session(immediate=True) as db:
                    task = db.get(DownloadTask, task_id)
                    if task.state in {"pausing", "paused", "cancelled"}:
                        return {"cancelled" if task.state == "cancelled" else "paused": True}
                    refresh = task.details.get("resource_type") == "page"
                    received = task.details.get("received_bytes", 0)
                    if received > high_water:
                        high_water, failures, stalled = received, 0, 0
                        task.details = {**task.details, "cooldowns": 0}
                        if not fragments:
                            attempt = 0
                    else:
                        stalled += 1
                    if not fragments:
                        failures += 1
                    delay = retry_delay(error, min(attempt, len(RETRY_DELAYS)-1), refreshable=refresh)
                    if refresh and status in {404, 410}:
                        delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS)-1)]
                    reason = (f"下载源返回 HTTP {status}" if status else
                              "连接超时" if isinstance(error, (httpx.TimeoutException, TimeoutError)) else "下载源连接中断或响应不完整")
                    if fragments:
                        reason = f"{len(exc.errors)} 个分片待补下 · {reason}"
                    cooldown = server_delay(error)
                    offline = policy.auto_recover and stalled > len(RETRY_DELAYS) and isinstance(
                        error, (httpx.ConnectError, httpx.ConnectTimeout))
                    if delay is None or attempt >= budget or cooldown > 30 or offline:
                        temporary = status in {None, 408, 429, 500, 502, 503, 504}
                        if policy.auto_recover and temporary and cooldown <= 86400:
                            cooldowns = task.details.get("cooldowns", 0)
                            seconds = max(cooldown, min(900, 60 * 2 ** min(cooldowns, 4)))
                            raise RetryLater(reason, seconds, cooldowns) from exc
                        if refresh and status in {401, 403, 404, 410}:
                            raise SourceExpired(reason + "，请检查来源") from exc
                        raise ValueError(f"{reason}，已保留下载进度；可重试或更换来源") from exc
                    phase = f"{reason}，{delay} 秒后重连（{attempt + 1}/{budget}）"
                    task.state, task.speed, task.eta = "downloading", 0, None
                    task.details = {**task.details, "retry_wait": True, "phase": phase}
                    amount = task.progress
                report(amount, phase)
                await wait_to_retry(delay)
    finally:
        connection_limit.reset(token)
        with session() as db:
            task = db.get(DownloadTask, task_id)
            task.details = {**task.details, "retry_wait": False}


async def _dispatch_download(task_id, report, internal=False):
    with session() as db:
        task = db.get(DownloadTask, task_id)
        if task.state == "archived":
            return {"skipped": True}
        details = dict(task.details)
        uri = task.uri
        headers = decrypt(details.get("headers_secret", ""))
        downloader = db.get(Downloader, task.downloader_id) if task.downloader_id else None
        remote_id = task.remote_id
        if details.get("rule_id"):
            rule = db.get(Rule, details["rule_id"])
            if not rule or not rule.enabled:
                raise ValueError("资源规则已停用或不存在")
            headers = {**resource_provider(rule.document).headers, **headers}
    # A remote failure can be retried without submitting the same torrent again.
    if downloader and remote_id:
        async with adapter(downloader) as remote:
            existing = next((item for item in await remote.tasks() if item["id"] == remote_id), None)
            if existing:
                if details.get("selected_paths") and not details.get("selection_applied"):
                    if existing["complete"]:
                        raise ValueError("下载已完成，不能重新选择文件；请接管现有结果或检查下载器")
                    await remote.action(remote_id, "pause")
                    await apply_file_selection(remote, remote_id, details)
                if not existing["complete"]:
                    await remote.action(remote_id, "resume")
                with session() as db:
                    task = db.get(DownloadTask, task_id)
                    task.state, task.error = "completed" if existing["complete"] else "downloading", ""
                    task.progress = existing.get("progress", task.progress)
                    task.details = {**task.details, "selection_applied": True}
                return {"remote_id": remote_id}
    resource_type = details.get("resource_type", "auto")
    if resource_type == "page":
        with session() as db:
            task = db.get(DownloadTask, task_id)
            task.state, task.error = "resolving", ""
            task.details = {**task.details, "phase": "解析中"}
        report(0, "解析播放地址")
        try:
            if selection := details.get("source_selection"):
                provider = resource_provider(rule.document)
                roads = await asyncio.wait_for(provider.chapters(selection["source"]), timeout=30)
                if selection["road"] >= len(roads):
                    raise ValueError("播放线路已失效，请重新选择来源")
                road = roads[selection["road"]]
                if selection.get("road_name") and road["name"] != selection["road_name"]:
                    raise ValueError("播放线路已变化，请重新选择来源")
                matches = [entry for entry in road["episodes"] if (entry.get("id") == selection["episode_id"]
                    if selection.get("episode_id") else entry["title"] == selection["title"])]
                if len(matches) != 1:
                    raise ValueError("原下载条目已变化，请重新选择来源")
                uri = matches[0]["url"]
            resolved = await asyncio.wait_for(resolve_media(uri, headers), timeout=120)
        except TimeoutError as exc:
            raise httpx.ReadTimeout("播放地址解析超时") from exc
        with session() as db:
            if db.get(DownloadTask, task_id).state == "cancelled":
                return {"cancelled": True}
        uri, headers, resource_type = resolved["url"], resolved["headers"], resolved["type"]
    if resource_type == "hls" or ".m3u8" in urlsplit(uri).path.lower():
        if internal:
            return await download_hls(task_id, uri, headers, report)
        return await controlled(task_id, lambda: download_hls(task_id, uri, headers, report))
    if details.get("builtin"):
        return await download_http(task_id, uri, headers, report)
    with session() as db:
        task = db.get(DownloadTask, task_id)
        downloader = db.get(Downloader, task.downloader_id) if task.downloader_id else None
        if not downloader:
            if uri.startswith(("torrent:", "magnet:")):
                raise ValueError("种子或磁链需要选择下载器：qBittorrent、Transmission 或 aria2")
            raise ValueError("未选择下载器；HTTP 直链请选择 aria2，只有 HLS 可以使用内置下载")
    if uri.startswith(("http://", "https://")) and ".torrent" not in urlsplit(uri).path.lower() and downloader.kind != "aria2":
        # Some RSS enclosure URLs do not end in .torrent; transfer their torrent bytes.
        from .network import bounded_request, client
        import base64
        async with client() as http:
            response = await bounded_request(http, "GET", uri, headers=headers,
                message="种子响应超过 8 MB；HTTP 媒体直链请选择 aria2 下载器")
            if not response.content.startswith(b"d"):
                raise ValueError("HTTP 媒体直链请选择 aria2 下载器")
            uri = "torrent:" + base64.b64encode(response.content).decode()
    async with adapter(downloader) as remote:
        selecting = bool(details.get("selected_paths") or details.get("selected_files"))
        identity = await remote.add(uri, {"task_id": task_id, "headers": headers, "paused": selecting})
        with session() as db:
            task = db.get(DownloadTask, task_id)
            task.remote_id = identity
            cancelled = task.state == "cancelled"
        if cancelled:
            await remote.action(identity, "remove")
            return {"cancelled": True}
        if details.get("selected_paths"):
            await apply_file_selection(remote, identity, details)
            await remote.action(identity, "resume")
        elif details.get("selected_files"):
            for _ in range(20):
                if await remote.files(identity):
                    break
                await asyncio.sleep(1)
            else:
                await remote.action(identity, "pause")
                raise ValueError("尚未取得种子文件列表，任务已暂停；请在下载器详情选集后继续")
            await remote.action(identity, "pause")
            await remote.action(identity, "select", indices=details["selected_files"])
            await remote.action(identity, "resume")
    with session() as db:
        task = db.get(DownloadTask, task_id)
        if task.state != "cancelled":
            task.remote_id, task.state, task.error = identity, "downloading", ""
            task.details = {**task.details, "selection_applied": True}
    return {"remote_id": identity}


async def apply_file_selection(remote, identity, details):
    files = []
    for _ in range(20):
        files = await remote.files(identity)
        if files:
            break
        await asyncio.sleep(0.25)
    wanted = details["selected_paths"]
    indices = []
    for expected in wanted:
        matches = [f for f in files if f["size"] == expected["size"] and (
            PurePosixPath(f["name"].replace("\\", "/")).as_posix() == expected["path"] or
            f["name"].replace("\\", "/").endswith("/" + expected["path"]))]
        if len(matches) != 1 or matches[0]["index"] in indices:
            raise ValueError("种子文件列表与下载器不一致，任务保持暂停；请检查文件后重试")
        indices.append(matches[0]["index"])
    await remote.action(identity, "select", indices=indices)
    verified = await remote.files(identity)
    if {f["index"] for f in verified if f["selected"]} != set(indices):
        raise ValueError("下载器未确认文件选择，任务保持暂停；请检查后重试")


def transfer_progress(task_id, report):
    started, last_update = time.monotonic(), 0.0

    def update(received, total, transferred, phase, *, force=False, fragments=None):
        nonlocal last_update
        current = time.monotonic()
        if not force and current - last_update < 0.5:
            return
        last_update = current
        amount = min(received / total, 0.99) if total else 0
        if fragments:
            amount = min(fragments[0] / max(fragments[1], 1) * 0.95, 0.95)
        with session(immediate=True) as db:
            task = db.get(DownloadTask, task_id)
            halted = task.state in {"pausing", "paused", "cancelled"}
            task.progress = amount
            task.speed = 0 if halted else transferred / max(current - started, 0.1)
            task.eta = None
            task.details = {**task.details, "received_bytes": received, "total_bytes": total,
                "phase": task.details.get("phase", phase) if halted else phase,
                **({"fragments_done": fragments[0], "fragments_total": fragments[1]} if fragments else {})}
        report(amount, phase)
    return update


async def finish_builtin(task_id, target, temp):
    if stop_state(task_id):
        return stopped(task_id)
    with session() as db:
        task = db.get(DownloadTask, task_id)
        task.details = {**task.details, "phase": "校验中"}
    info = await probe(target if target.exists() else temp)
    if not info.get("streams"):
        raise ValueError("下载结果未通过媒体检查，临时文件保留")
    # Serialize publication with pause/cancel, which run on HTTP worker threads.
    # Whichever acquires the write transaction first determines the outcome.
    with session(immediate=True) as db:
        task = db.get(DownloadTask, task_id)
        if task.state in {"pausing", "paused", "cancelled"}:
            return {"cancelled" if task.state == "cancelled" else "paused": True}
        if not target.exists():
            os.replace(temp, target)
        task.details = {**task.details, "media_info": info, "phase": "下载完成"}
        task.state, task.progress, task.speed, task.eta = "completed", 1, 0, None
    await register_completed(task_id, [{"path": str(target), "name": task.title, "size": target.stat().st_size}])
    return {"path": str(target)}


async def download_http(task_id, uri, headers, report):
    from .http_download import fetch_video
    if not shutil.which("ffprobe"):
        raise ValueError("内置视频下载需要 ffprobe，请使用包含 FFmpeg 的应用镜像")
    if stop_state(task_id):
        return stopped(task_id)
    with session() as db:
        task = db.get(DownloadTask, task_id)
        root = checked_path(get_setting(db, "storage").get("download_path", "/data/downloads"), True)
        suffix = PurePosixPath(urlsplit(uri).path).suffix.lower()
        attempt_id = task.details.get("attempt_id", task_id)
        target = checked_path(task.details["local_path"]) if task.details.get("local_path") else root / (attempt_id + (suffix if suffix in VIDEO_EXTENSIONS else ".mp4"))
        temp = target.with_suffix(".part" + target.suffix)
        checkpoint = task.details.get("http_resume", {})
        task.state = "downloading"
        task.details = {**task.details, "engine": "http", "local_path": str(target), "phase": "连接中"}
    def save(value):
        with session() as db:
            task = db.get(DownloadTask, task_id)
            task.details = {**task.details, "http_resume": value}
    if not target.exists():
        try:
            await fetch_video(uri, headers, temp, checkpoint, save, transfer_progress(task_id, report))
        except OSError as exc:
            raise ValueError(f"无法写入下载目录，请检查挂载、权限和空间：{exc}") from exc
    return await finish_builtin(task_id, target, temp)


async def download_hls(task_id, uri, headers, report):
    from .hls_download import prepare_hls
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise ValueError("找不到 FFmpeg / ffprobe；请使用包含 FFmpeg 的应用镜像")
    if stop_state(task_id):
        return stopped(task_id)
    with session() as db:
        task = db.get(DownloadTask, task_id)
        root = checked_path(get_setting(db, "storage").get("download_path", "/data/downloads"), True)
        attempt_id = task.details.get("attempt_id", task_id)
        target = checked_path(task.details["local_path"]) if task.details.get("local_path") else root / f"{attempt_id}.mkv"
        temp = target.with_suffix(".part.mkv")
        task.state = "downloading"
        task.details = {**task.details, "local_path": str(target), "engine": "ffmpeg", "phase": "连接中"}
    cache = target.parent / f".anitrack-{attempt_id}"
    if cache.is_symlink():
        raise ValueError("下载缓存目录不能是符号链接")
    if not target.exists():
        update = transfer_progress(task_id, report)
        last_completed = -1

        def fragments(received, completed, total, transferred):
            nonlocal last_completed
            force = completed != last_completed and completed in {2, total}
            last_completed = completed
            update(received, 0, transferred, "下载中", fragments=(completed, total), force=force)
        try:
            playlist = await prepare_hls(uri, headers, cache, fragments)
        except FragmentFailure as exc:
            update(exc.received, 0, exc.received, "等待补下", fragments=(last_completed, exc.total), force=True)
            raise
        except OSError as exc:
            raise ValueError(f"无法写入下载目录，请检查挂载、权限和空间：{exc}") from exc
        with session() as db:
            task = db.get(DownloadTask, task_id)
            task.details = {**task.details, "phase": "封装中"}
        if stop_state(task_id):
            return stopped(task_id)
        cache_size = sum(path.stat().st_size for path in cache.iterdir() if path.is_file())
        if shutil.disk_usage(target.parent).free < cache_size + 16 * 1024 * 1024:
            raise ValueError("视频封装空间不足，已保留分片；释放下载目录空间后重试")
        # All upstream references have been replaced by generated local names.
        arguments = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-protocol_whitelist", "file,crypto",
            "-allowed_extensions", "ALL", "-i", str(playlist), "-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-c", "copy", str(temp)]
        launch = asyncio.create_task(asyncio.create_subprocess_exec(*arguments,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE))
        try:
            process = await asyncio.shield(launch)
        except asyncio.CancelledError:
            process = await launch
            if process.returncode is None:
                process.kill()
            await process.communicate()
            raise
        communication = asyncio.create_task(process.communicate())
        try:
            await asyncio.shield(communication)
            if process.returncode:
                raise ValueError("视频封装失败，已保留分片，可重试")
        finally:
            if process.returncode is None:
                process.kill()
            await communication
    result = await finish_builtin(task_id, target, temp)
    if result.get("path") and cache.exists():
        # This directory contains only this task's generated fragments. Never
        # recursively remove a configured media or download root.
        for item in cache.iterdir():
            if item.is_file() and not item.is_symlink():
                item.unlink()
        try:
            cache.rmdir()
        except OSError:
            pass
    return result


async def register_completed(task_id, files):
    files = [item for item in files if checked_path(item["path"]).suffix.lower() in VIDEO_EXTENSIONS]
    with session() as db:
        task = db.get(DownloadTask, task_id)
        if task.state in {"pausing", "paused", "cancelled", "archived"} or task.details.get("file_ids"):
            return
        if not task.library_id:
            task.state = "completed"
            return
        work = db.get(Work, task.work_id) if task.work_id else None
        library = db.get(Library, task.library_id)
        ids, mapping_conflicts = [], []
        for item in files:
            path = checked_path(item["path"], True)
            parsed = parse_name(item.get("name") or path.name)
            season, episode = parsed.get("season") if parsed.get("season") is not None else task.season, parsed.get("episode")
            episode_end = parsed.get("episode_end")
            bound_episode = len(files) == 1 and task.season is not None and task.episode is not None
            if bound_episode:
                # A chosen/subscription episode is already in target numbering.
                # Do not apply an absolute mapping to that target a second time.
                season, episode = task.season, task.episode
                episode_end = task.details.get("episode_end") or episode_end
            elif work and episode is not None and parsed.get("season") is None:
                mapping = db.scalar(select(EpisodeMapping).where(EpisodeMapping.work_id == work.id,
                    EpisodeMapping.source == "absolute", EpisodeMapping.source_episode == str(episode)))
                if mapping:
                    season, episode = mapping.season, mapping.episode
            if work and work.kind == "movie":
                season, episode, episode_end = None, None, None
            existing = db.scalar(select(MediaFile).where(MediaFile.path == str(path)))
            if existing:
                ids.append(existing.id)
                if (existing.work_id, existing.season, existing.episode, existing.episode_end) != (
                        task.work_id, season, episode, episode_end):
                    mapping_conflicts.append("已有文件的作品或季集与下载任务不一致，请确认映射")
                continue
            media = MediaFile(path=str(path), library_id=library.id, work_id=work.id if work else None,
                season=season, episode=episode, episode_end=episode_end, size=path.stat().st_size,
                mtime=path.stat().st_mtime, parsed=parsed, state="matched" if work and work.confirmed else "unmatched",
                media_info=task.details.get("media_info", {}) if len(files) == 1 else {})
            db.add(media)
            db.flush()
            ids.append(media.id)
        task.details = {**task.details, "file_ids": ids}
        task.error = ""
        if not ids:
            task.state, task.error = "awaiting_match", "未找到可归档的视频文件"
        elif not work or not work.confirmed:
            task.state = "awaiting_match"
        elif task.details.get("auto_organize") and task.details.get("origin") != "manual":
            # Legacy subscription tasks carry auto_organize without origin.
            # A multi-file torrent has no confirmed per-file map in this model.
            media = db.get(MediaFile, ids[0])
            if len(ids) != 1:
                task.state, task.error = "awaiting_match", "下载包含多个视频，请确认各文件的作品与季集"
                return
            if mapping_conflicts:
                task.state, task.error = "awaiting_match", mapping_conflicts[0]
                return
            if work.kind == "tv" and (task.season is None or task.episode is None
                    or media.episode_end not in {None, media.episode}):
                task.state, task.error = "awaiting_match", "下载的季集或合集对应尚未明确，请确认后归档"
                return
            plan = make_plan(db, ids, library.id)
            task.details = {**task.details, "plan_id": plan.id}
            if any(e["status"] == "conflict" for e in plan.entries):
                task.state, task.error = "awaiting_match", "整理存在冲突，请在整理页面处理"
            else:
                task.state = "ready_to_archive"
                db.add(Job(kind="archive", payload={"task_id": task_id, "plan_id": plan.id}))
        else:
            task.state = "awaiting_approval"


async def sync_downloads(report=lambda *_: None):
    with session() as db:
        downloaders = list(db.scalars(select(Downloader).where(Downloader.enabled.is_(True))))
    for downloader in downloaders:
        try:
            async with adapter(downloader) as remote:
                rows = await remote.tasks()
                with session() as db:
                    tasks = list(db.scalars(select(DownloadTask).where(DownloadTask.downloader_id == downloader.id,
                        DownloadTask.state.in_(["downloading", "paused", "seeding", "completed", "awaiting_path"]),
                        DownloadTask.cleaned_at.is_(None))) )
                for task in tasks:
                    row = next((r for r in rows if r["id"] == task.remote_id or r.get("following") == task.remote_id), None)
                    if not row:
                        continue
                    with session() as db:
                        current = db.get(DownloadTask, task.id)
                        if current.state == "cancelled":
                            continue
                        current.remote_id, current.progress, current.speed, current.eta = row["id"], row["progress"], row.get("speed", 0), row.get("eta")
                        current.state, current.error = row["state"], row.get("error", "")
                        current.details = {**current.details, "remote": row}
                        if current.state == "failed":
                            current.episode_key = None
                    if not row["complete"] or task.details.get("file_ids"):
                        continue
                    options = downloader.options
                    if options.get("archive_policy") == "seed":
                        ratio = float(options.get("seed_ratio", 1))
                        seconds = int(options.get("seed_minutes", 0)) * 60
                        if (row.get("ratio", 0) or 0) < ratio and (not seconds or (row.get("seed_seconds", 0) or 0) < seconds):
                            with session() as db:
                                db.get(DownloadTask, task.id).state = "seeding"
                            continue
                    await remote.action(row["id"], "pause")
                    if not task.library_id:
                        continue
                    try:
                        remote_files = await remote.files(row["id"])
                        files = []
                        for item in remote_files:
                            if not item["selected"] or item["progress"] < 1:
                                continue
                            remote_path = item["name"] if item["name"].startswith(("/", "\\")) or ":" in item["name"][:3] else row.get("save_path", "").rstrip("/") + "/" + item["name"]
                            path = checked_path(map_remote_path(remote_path, options.get("path_mappings", [])), True)
                            files.append({"path": str(path), "name": item["name"], "size": item["size"]})
                        await register_completed(task.id, files)
                    except (ValueError, OSError) as exc:
                        with session() as db:
                            current = db.get(DownloadTask, task.id)
                            current.state, current.error = "awaiting_path", f"下载完成，等待配置目录：{exc}。请检查 Docker 挂载和路径映射后重试"
            with session() as db:
                set_setting(db, "downloader_health:" + downloader.id, {"error": ""})
        except Exception as exc:
            with session() as db:
                set_setting(db, "downloader_health:" + downloader.id, {"error": str(exc)})
    return {"checked": len(downloaders)}


async def organize_downloads(plan_id, identities, report):
    # Verify every downloader before moving any selected file.
    for identity in identities:
        with session() as db:
            task = db.get(DownloadTask, identity)
            downloader = db.get(Downloader, task.downloader_id) if task.downloader_id else None
        if downloader and task.remote_id and not task.details.get("detached"):
            async with adapter(downloader) as remote:
                existing = next((t for t in await remote.tasks() if t["id"] == task.remote_id), None)
                if existing and not existing["complete"]:
                    raise ValueError("任务尚未下载完成，不能移动文件")
                if existing:
                    await remote.action(task.remote_id, "pause")
                    await remote.action(task.remote_id, "remove")
            with session() as db:
                row = db.get(DownloadTask, identity)
                row.details = {**row.details, "detached": True}
    result = await execute_plan(plan_id, report)
    for identity in identities:
        with session() as db:
            task = db.get(DownloadTask, identity)
            ids = task.details.get("file_ids", [])
            files = list(db.scalars(select(MediaFile).where(MediaFile.id.in_(ids))))
            complete = sum(f.state == "organized" for f in files)
            task.details = {**task.details, "organized_files": complete, "total_files": len(ids)}
            task.state, task.error = ("archived" if complete == len(ids) else "awaiting_approval"), ""
    return result


async def archive_download(task_id, plan_id, report):
    with session() as db:
        task = db.get(DownloadTask, task_id)
        downloader = db.get(Downloader, task.downloader_id) if task.downloader_id else None
        detached = task.details.get("detached", False)
        plan = db.get(OrganizationPlan, plan_id)
        if not plan or any(e["status"] == "conflict" for e in plan.entries):
            raise ValueError("请先解决整理冲突")
        if plan.state == "preview":
            for entry in plan.entries:
                source = checked_path(entry["source"], True)
                if source.stat().st_size != entry["size"]:
                    raise ValueError("下载文件状态发生变化，请重新预览")
        identity = task.remote_id
    if downloader and identity and not detached:
        async with adapter(downloader) as remote:
            existing = next((r for r in await remote.tasks() if r["id"] == identity), None)
            if existing:
                if not existing["complete"]:
                    raise ValueError("任务尚未下载完成")
                await remote.action(identity, "pause")
                await remote.action(identity, "remove")
        with session() as db:
            task = db.get(DownloadTask, task_id)
            task.details = {**task.details, "detached": True}
    result = await execute_plan(plan_id, report)
    with session() as db:
        task = db.get(DownloadTask, task_id)
        task.state, task.error = "archived", ""
        value = get_setting(db, "upscale")
        if value.get("automatic") and task.details.get("engine") in {"http", "ffmpeg"}:
            from .upscale import enqueue_files
            files = list(db.scalars(select(MediaFile).where(MediaFile.id.in_(task.details.get("file_ids", [])))))
            enqueue_files(db, [f for f in files if f.state == "organized" and
                f.path.lower().endswith((".mp4", ".mkv"))], value)
    return result
