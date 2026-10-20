import asyncio
import os
import shutil
import time
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from sqlalchemy import select

from .db import get_setting, session, set_setting
from .downloaders import adapter
from .media import VIDEO_EXTENSIONS, episode_status, parse_name, probe
from .models import DownloadTask, Downloader, EpisodeMapping, Job, Library, MediaFile, OrganizationPlan, Rule, Work
from .organizer import execute_plan, make_plan
from .paths import checked_path, map_remote_path
from .resources import KazumiProvider, resolve_media, resource_key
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


def enqueue_download(db, data: DownloadInput):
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
    if existing:
        return existing, False
    if data.work_id and data.episode is not None:
        status = next((e for e in episode_status(db, data.work_id) if e["season"] == data.season and e["number"] == data.episode), None)
        if status and (status["state"] in {"collected", "downloading"} or (
                status["state"] == "unaired" and not (data.builtin and data.rule_id))):
            raise ValueError("该集已收录、正在下载或尚未播出")
    task = DownloadTask(downloader_id=data.downloader_id, work_id=data.work_id, library_id=data.library_id,
        season=data.season, episode=data.episode, title=data.title, uri=data.uri, resource_key=key, episode_key=episode_key,
        details={"resource_type": data.resource_type, "headers_secret": encrypt(data.headers), "selected_files": data.selected_files,
                 "rule_id": data.rule_id, "origin": data.origin, "auto_organize": auto_organize,
                 "episode_end": data.episode_end, "builtin": data.builtin})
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
        task = db.get(DownloadTask, task_id)
        if task.state in {"cancelled", "archived"}:
            return {"cancelled": True}
        details = dict(task.details)
        uri = task.uri
        headers = decrypt(details.get("headers_secret", ""))
        downloader = db.get(Downloader, task.downloader_id) if task.downloader_id else None
        remote_id = task.remote_id
        if details.get("rule_id"):
            rule = db.get(Rule, details["rule_id"])
            if not rule or not rule.enabled:
                raise ValueError("资源规则已停用或不存在")
            headers = {**KazumiProvider(rule.document).headers, **headers}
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
            resolved = await asyncio.wait_for(resolve_media(uri, headers), timeout=120)
        except TimeoutError as exc:
            raise ValueError("播放地址解析超时，请重试或更换来源") from exc
        with session() as db:
            if db.get(DownloadTask, task_id).state == "cancelled":
                return {"cancelled": True}
        uri, headers, resource_type = resolved["url"], resolved["headers"], resolved["type"]
    if resource_type == "hls" or ".m3u8" in urlsplit(uri).path.lower():
        return await download_hls(task_id, uri, headers, report)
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


async def download_http(task_id, uri, headers, report):
    from .network import client, http_url
    http_url(uri)
    if not shutil.which("ffprobe"):
        raise ValueError("内置视频下载需要 ffprobe，请使用包含 FFmpeg 的应用镜像")
    with session() as db:
        task = db.get(DownloadTask, task_id)
        root = checked_path(get_setting(db, "storage").get("download_path", "/data/downloads"), True)
        suffix = PurePosixPath(urlsplit(uri).path).suffix.lower()
        target = root / (task_id + (suffix if suffix in VIDEO_EXTENSIONS else ".mp4"))
        temp = target.with_suffix(".part" + target.suffix)
        task.state = "downloading"
        task.details = {**task.details, "engine": "http", "local_path": str(target), "phase": "连接中"}
    if not target.exists():
        received, last_report = 0, 0
        started = time.monotonic()
        try:
            async with client() as http:
                async with http.stream("GET", uri, headers=headers) as response:
                    response.raise_for_status()
                    total = int(response.headers.get("content-length", 0))
                    if total and shutil.disk_usage(root).free < total + 16 * 1024 * 1024:
                        raise ValueError("下载目录空间不足")
                    with temp.open("wb") as stream:
                        async for chunk in response.aiter_bytes(256 * 1024):
                            with session() as db:
                                if db.get(DownloadTask, task_id).state == "cancelled":
                                    return {"cancelled": True}
                            stream.write(chunk)
                            received += len(chunk)
                            if received - last_report >= 1024 * 1024 or (total and received >= total):
                                amount = min(received / total, 0.99) if total else 0
                                with session() as db:
                                    task = db.get(DownloadTask, task_id)
                                    task.progress = amount
                                    task.speed = received / max(time.monotonic() - started, 0.1)
                                    task.details = {**task.details, "received_bytes": received, "total_bytes": total, "phase": "下载中"}
                                report(amount, f"视频下载中 · {received // 1048576} MB")
                                last_report = received
                    if total and total != received:
                        raise ValueError("下载内容不完整，请重试")
            with session() as db:
                task = db.get(DownloadTask, task_id)
                task.details = {**task.details, "phase": "校验中"}
            info = await probe(temp)
            if not info.get("streams"):
                raise ValueError("下载结果不是有效媒体，请检查来源后重试")
            with session() as db:
                task = db.get(DownloadTask, task_id)
                if task.state == "cancelled":
                    return {"cancelled": True}
                task.details = {**task.details, "media_info": info}
            os.replace(temp, target)
        except OSError as exc:
            raise ValueError(f"无法写入下载目录，请检查挂载、权限和空间：{exc}") from exc
    with session() as db:
        task = db.get(DownloadTask, task_id)
        task.state, task.progress = "completed", 1
    await register_completed(task_id, [{"path": str(target), "name": task.title}])
    return {"path": str(target)}


async def download_hls(task_id, uri, headers, report):
    if not shutil.which("ffmpeg"):
        raise ValueError("找不到 FFmpeg；请使用包含 FFmpeg 的应用镜像")
    with session() as db:
        task = db.get(DownloadTask, task_id)
        config = get_setting(db, "storage")
        target_root = checked_path(config.get("download_path", "/data/downloads"), True)
        target = target_root / f"{task_id}.mkv"
        temp = target.with_suffix(".part.mkv")
        task.state = "downloading"
        task.details = {**task.details, "local_path": str(target), "engine": "ffmpeg", "phase": "连接中"}
    if not target.exists():
        arguments = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-progress", "pipe:1", "-nostats", "-protocol_whitelist", "http,https,tcp,tls,crypto",
                     "-rw_timeout", "30000000"]
        if headers:
            arguments += ["-headers", "".join(f"{key}: {value}\r\n" for key, value in headers.items())]
        arguments += ["-i", uri, "-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-c", "copy", str(temp)]
        process = await asyncio.create_subprocess_exec(*arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        measured = {"seconds": 0.0}
        async def capture():
            async def progress_lines():
                while line := await process.stdout.readline():
                    key, _, value = line.decode(errors="replace").strip().partition("=")
                    if key == "out_time_us" and value.isdigit():
                        measured["seconds"] = int(value) / 1_000_000
            await asyncio.gather(progress_lines(), process.stderr.read())
            await process.wait()
        communication = asyncio.create_task(capture())
        started = time.monotonic()
        try:
            while not communication.done():
                await asyncio.wait({communication}, timeout=2)
                with session() as db:
                    if db.get(DownloadTask, task_id).state == "cancelled":
                        process.terminate()
                        await communication
                        return {"cancelled": True}
                    task = db.get(DownloadTask, task_id)
                    size = temp.stat().st_size if temp.exists() else 0
                    task.speed = size / max(time.monotonic() - started, 0.1)
                    task.details = {**task.details, "received_bytes": size, "media_seconds": measured["seconds"], "phase": "下载中" if size else "连接中"}
                report(0, f"流媒体下载中 · 已写入 {temp.stat().st_size // 1048576 if temp.exists() else 0} MB")
            await communication
            if process.returncode:
                raise ValueError("流媒体下载失败；请检查资源是否过期后重试，重试会重新解析播放页")
            with session() as db:
                task = db.get(DownloadTask, task_id)
                task.details = {**task.details, "phase": "校验中"}
            info = await probe(temp)
            if not info.get("streams"):
                raise ValueError("下载结果未通过媒体检查，临时文件保留")
            with session() as db:
                task = db.get(DownloadTask, task_id)
                if task.state == "cancelled":
                    return {"cancelled": True}
                task.details = {**task.details, "media_info": info}
            os.replace(temp, target)
        except BaseException:
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
    with session() as db:
        task = db.get(DownloadTask, task_id)
        task.state, task.progress = "completed", 1
    await register_completed(task_id, [{"path": str(target), "name": task.title, "size": target.stat().st_size}])
    return {"path": str(target)}


async def register_completed(task_id, files):
    files = [item for item in files if checked_path(item["path"]).suffix.lower() in VIDEO_EXTENSIONS]
    with session() as db:
        task = db.get(DownloadTask, task_id)
        if task.state in {"cancelled", "archived"} or task.details.get("file_ids"):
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
