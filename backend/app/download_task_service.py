from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from .database import connect
from .db import get_settings, now
from .downloader_service import backend_key, provider_key, settings_for_attempt
from .library import render_episode_file_name, target_dir
from .runtime_service import ACTIVE_DOWNLOAD_STATUSES
from .sync_service import local_episode_path
from .utils import row_to_dict


FINAL_DOWNLOAD_STATUSES = {"completed", "failed", "cancelled"}
DOWNLOAD_STATUS_MAP = {
    "running": "downloading",
    "submitted": "downloading",
    "remote_downloading": "downloading",
    "remote_completed": "completed",
    "local_copying": "completed",
}


def canonical_download_status(value: str) -> str:
    key = str(value or "pending").strip().lower()
    return DOWNLOAD_STATUS_MAP.get(key, key or "pending")


def download_phase(value: str) -> str:
    status = canonical_download_status(value)
    if status in {"pending", "submitting", "downloading", "completed", "failed", "cancelled", "paused"}:
        return status
    return "pending"


def download_status_text(value: str, provider: str = "") -> str:
    return {
        "pending": "排队中",
        "submitting": "提交下载器",
        "downloading": "下载中",
        "completed": "下载完成",
        "failed": "失败",
        "cancelled": "已取消",
        "paused": "已暂停",
    }.get(download_phase(value), value or "排队中")


def human_size(value: int | str | None) -> str:
    try:
        size = max(0, int(value or 0))
    except (TypeError, ValueError):
        size = 0
    if size <= 0:
        return ""
    units = ["B", "KB", "MB", "GB", "TB"]
    amount = float(size)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{int(amount)} B" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{size} B"


def provider_index_from_key(value: str) -> int:
    text = str(value or "")
    if "#" not in text:
        return 0
    try:
        return max(0, int(text.rsplit("#", 1)[1]) - 1)
    except ValueError:
        return 0


def load_userdata(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _source_type(source_ref: str) -> str:
    text = str(source_ref or "").strip().lower()
    if text.startswith("magnet:"):
        return "magnet"
    if text.endswith(".torrent") or "download" in text:
        return "torrent"
    if "://" not in text:
        try:
            if Path(text).exists():
                return "local"
        except OSError:
            pass
    if Path(str(source_ref or "")).drive:
        return "local"
    return "url"


def _stable_key(prefix: str, *parts: Any) -> str:
    joined = ":".join(str(part) for part in parts)
    digest = hashlib.sha1(joined.encode("utf-8", errors="ignore")).hexdigest()[:24]
    return f"{prefix}:{digest}"


def active_download_exists(conn, entry_id: int, episode_number: int) -> bool:
    placeholders = ",".join("?" for _ in ACTIVE_DOWNLOAD_STATUSES)
    row = conn.execute(
        f"""
        SELECT 1
        FROM download_tasks
        WHERE kind='episode'
          AND user_key LIKE ?
          AND status IN ({placeholders})
        LIMIT 1
        """,
        (f"episode:{int(entry_id)}:{int(episode_number)}:%", *ACTIVE_DOWNLOAD_STATUSES),
    ).fetchone()
    return bool(row)


def selected_episode_resource(conn, entry_id: int, episode_number: int):
    return conn.execute(
        """
        SELECT *
        FROM episode_resources
        WHERE entry_id=? AND episode_number=?
        ORDER BY selected DESC, id DESC
        LIMIT 1
        """,
        (entry_id, episode_number),
    ).fetchone()


def _source_to_release_fields(source_ref: str) -> tuple[str, str]:
    text = str(source_ref or "").strip()
    if text.startswith("magnet:"):
        return "", text
    return text, ""


def ensure_release_for_episode(conn, episode) -> int:
    release_id = int(episode["release_id"] or 0)
    if release_id > 0:
        exists = conn.execute("SELECT id FROM releases WHERE id=?", (release_id,)).fetchone()
        if exists:
            return release_id
    source_ref = str(episode["resource_ref"] or "").strip()
    if not source_ref:
        return 0
    entry = conn.execute(
        """
        SELECT id, display_title, title_cn, title_raw, season_number, year, media_type
        FROM entries
        WHERE id=?
        """,
        (int(episode["entry_id"] or 0),),
    ).fetchone()
    if not entry:
        return 0
    torrent_url, magnet = _source_to_release_fields(source_ref)
    digest = hashlib.sha1(source_ref.encode("utf-8", errors="ignore")).hexdigest()[:24]
    guid = f"episode:{int(episode['entry_id'] or 0)}:{int(episode['episode_number'] or 0)}:{digest}"
    ts = now()
    title = str(episode["source_title"] or entry["display_title"] or entry["title_cn"] or entry["title_raw"] or source_ref)
    conn.execute(
        """
        INSERT INTO releases
          (series_id, entry_id, episode_number, guid, title, subtitle_group, resolution, language,
           subtitle_format, torrent_url, magnet, published_at, selected, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        ON CONFLICT(guid) DO UPDATE SET
          title=excluded.title,
          subtitle_group=excluded.subtitle_group,
          resolution=excluded.resolution,
          language=excluded.language,
          subtitle_format=excluded.subtitle_format,
          torrent_url=excluded.torrent_url,
          magnet=excluded.magnet,
          selected=1,
          updated_at=excluded.updated_at
        """,
        (
            int(episode["series_id"] or episode["entry_id"] or 0),
            int(episode["entry_id"] or 0),
            int(episode["episode_number"] or 0),
            guid,
            title,
            str(episode["subtitle_group"] or ""),
            str(episode["resolution"] or ""),
            str(episode["language"] or ""),
            str(episode["subtitle_format"] or ""),
            torrent_url,
            magnet,
            ts,
            ts,
            ts,
        ),
    )
    row = conn.execute("SELECT id FROM releases WHERE guid=?", (guid,)).fetchone()
    release_id = int(row["id"] or 0) if row else 0
    if release_id > 0:
        conn.execute(
            "UPDATE episodes SET release_id=?, updated_at=? WHERE id=?",
            (release_id, ts, int(episode["id"] or 0)),
        )
    return release_id


def create_download_task(
    *,
    kind: str,
    source_ref: str,
    target_dir: str,
    title: str = "",
    target_name: str = "",
    group_id: str = "",
    user_key: str = "",
    callback_topic: str = "",
    userdata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings_for_attempt(get_settings(), 0)
    provider = provider_key(settings)
    backend = backend_key(settings)
    key = user_key or _stable_key(kind or "generic", provider, source_ref, target_dir, target_name, group_id)
    ts = now()
    payload = dict(userdata or {})
    payload.setdefault("kind", kind or "generic")
    payload.setdefault("provider", provider)
    with connect() as conn:
        existing = conn.execute("SELECT * FROM download_tasks WHERE user_key=?", (key,)).fetchone()
        if existing and canonical_download_status(str(existing["status"] or "")) in ACTIVE_DOWNLOAD_STATUSES:
            return {"queued": False, "task": row_to_dict(existing), "reason": "已有活跃下载任务"}
        conn.execute(
            """
            INSERT INTO download_tasks
              (user_key, group_id, kind, title, source_ref, source_type, provider, provider_index, provider_key,
               backend, status, phase, attempts, target_dir, target_name, remote_path, callback_topic,
               userdata_json, retry_after, last_error, progress, progress_text, created_at, updated_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'pending', 0, ?, ?, '', ?, ?, '', '', 0, '排队中', ?, ?, ?)
            ON CONFLICT(user_key) DO UPDATE SET
              group_id=excluded.group_id,
              kind=excluded.kind,
              title=excluded.title,
              source_ref=excluded.source_ref,
              source_type=excluded.source_type,
              provider=excluded.provider,
              provider_index=excluded.provider_index,
              provider_key=excluded.provider_key,
              backend=excluded.backend,
              status='pending',
              phase='pending',
              attempts=0,
              submission_id='',
              provider_file_id='',
              target_dir=excluded.target_dir,
              target_name=excluded.target_name,
              remote_path='',
              callback_topic=excluded.callback_topic,
              userdata_json=excluded.userdata_json,
              retry_after='',
              last_error='',
              progress=0,
              progress_text='排队中',
              total_size=0,
              downloaded_size=0,
              speed_bytes=0,
              eta_seconds=0,
              updated_at=excluded.updated_at,
              last_seen_at=excluded.last_seen_at
            """,
            (
                key,
                group_id,
                kind or "generic",
                title or target_name or source_ref,
                source_ref,
                _source_type(source_ref),
                provider,
                provider_index_from_key(provider),
                provider,
                backend,
                target_dir,
                target_name,
                callback_topic,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                ts,
                ts,
                ts,
            ),
        )
        task = conn.execute("SELECT * FROM download_tasks WHERE user_key=?", (key,)).fetchone()
    return {"queued": True, "task": row_to_dict(task), "reason": "已创建下载任务"}


def queue_download_for_episode(episode_id: int, *, reset_cancelled: bool = False) -> dict[str, Any]:
    if episode_id <= 0:
        return {"queued": False, "reason": "缺少 episode_id"}
    with connect() as conn:
        episode = conn.execute("SELECT * FROM episodes WHERE id=?", (episode_id,)).fetchone()
        if not episode:
            return {"queued": False, "reason": "集数不存在"}
        if int(episode["watchable"] or 0) == 1:
            return {"queued": False, "reason": "本地文件已存在"}
        release_id = ensure_release_for_episode(conn, episode)
    return queue_download_for_release(release_id, reset_cancelled=reset_cancelled)


def queue_download_for_release(release_id: int, *, reset_cancelled: bool = False) -> dict[str, Any]:
    if release_id <= 0:
        return {"queued": False, "reason": "缺少 release_id"}
    settings = settings_for_attempt(get_settings(), 0)
    with connect() as conn:
        release = conn.execute(
            """
            SELECT r.*, e.display_title, e.title_raw, e.title_cn, e.bangumi_id, e.tmdb_id,
                   e.year, e.season_number, e.media_type, e.target_library_id
            FROM releases r
            JOIN entries e ON e.id=r.entry_id
            WHERE r.id=?
            """,
            (release_id,),
        ).fetchone()
        if not release:
            return {"queued": False, "reason": "发布不存在"}
        entry_id = int(release["entry_id"] or 0)
        episode_number = int(release["episode_number"] or 0)
        local_asset = conn.execute(
            """
            SELECT id
            FROM local_assets
            WHERE entry_id=? AND episode_number=? AND status='synced'
            LIMIT 1
            """,
            (entry_id, episode_number),
        ).fetchone()
        if local_asset:
            return {"queued": False, "reason": "本地文件已存在"}
        if active_download_exists(conn, entry_id, episode_number):
            return {"queued": False, "reason": "已有活跃下载任务"}
        resource = selected_episode_resource(conn, entry_id, episode_number)
        episode = conn.execute(
            "SELECT id FROM episodes WHERE entry_id=? AND episode_number=? ORDER BY id DESC LIMIT 1",
            (entry_id, episode_number),
        ).fetchone()
        source_ref = str((resource and resource["source_ref"]) or release["magnet"] or release["torrent_url"] or "")
        if not source_ref:
            return {"queued": False, "reason": "缺少下载链接"}
        remote_target = target_dir(dict(release), settings)
        remote_name = render_episode_file_name(
            dict(release),
            episode_number,
            "",
            settings,
            str(release["title"] or ""),
            source_ref,
        )
        target_local_path = local_episode_path({"artifact_name": remote_name, "episode_number": episode_number}, dict(release), settings)
        provider = provider_key(settings)
        user_key = f"episode:{entry_id}:{episode_number}:{provider}"
        existing = conn.execute("SELECT * FROM download_tasks WHERE user_key=?", (user_key,)).fetchone()
        if existing and canonical_download_status(str(existing["status"] or "")) == "cancelled" and not reset_cancelled:
            return {"queued": False, "reason": "该集下载已取消，需手动重试"}
        episode_id = int(episode["id"] or 0) if episode else 0
        episode_resource_id = int(resource["id"] or 0) if resource else 0
    queued = create_download_task(
        kind="episode",
        source_ref=source_ref,
        target_dir=remote_target,
        target_name=remote_name,
        title=f"{release['display_title'] or release['title_cn'] or release['title_raw'] or release['title']} 第{episode_number}集",
        user_key=user_key,
        callback_topic="episode.download",
        userdata={
            "kind": "episode",
            "release_id": release_id,
            "entry_id": entry_id,
            "episode_id": episode_id,
            "episode_resource_id": episode_resource_id,
            "episode_number": episode_number,
            "target_local_path": target_local_path,
            "media_type": str(release["media_type"] or "anime"),
        },
    )
    task = queued.get("task") or {}
    task_id = int(task.get("id") or 0)
    if task_id > 0:
        ts = now()
        with connect() as conn:
            conn.execute(
                """
                UPDATE episodes
                SET last_download_job_id=?, updated_at=?
                WHERE entry_id=? AND episode_number=?
                """,
                (task_id, ts, entry_id, episode_number),
            )
            conn.execute(
                """
                UPDATE episode_resources
                SET status='queued', updated_at=?
                WHERE entry_id=? AND episode_number=? AND selected=1
                """,
                (ts, entry_id, episode_number),
            )
    return queued


def record_download_event(task_id: int, event_type: str, payload: dict[str, Any] | None = None) -> None:
    with connect() as conn:
        task = conn.execute("SELECT group_id FROM download_tasks WHERE id=?", (task_id,)).fetchone()
        conn.execute(
            """
            INSERT INTO download_task_events (task_id, group_id, event_type, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                int(task_id or 0),
                str(task["group_id"] or "") if task else "",
                event_type,
                json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
                now(),
            ),
        )


def _task_display_title(item: dict[str, Any], userdata: dict[str, Any]) -> str:
    title = str(item.get("title") or "").strip()
    if title:
        return title
    if item.get("kind") == "episode":
        entry_id = int(userdata.get("entry_id") or 0)
        episode_number = int(userdata.get("episode_number") or 0)
        with connect() as conn:
            entry = conn.execute(
                "SELECT display_title, title_cn, title_raw FROM entries WHERE id=?",
                (entry_id,),
            ).fetchone()
        name = str(entry["display_title"] or entry["title_cn"] or entry["title_raw"] or "未命名条目") if entry else "未命名条目"
        return f"{name} 第{episode_number or '-'}集"
    return str(item.get("target_name") or item.get("source_ref") or "下载任务")


def list_download_tasks(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM download_tasks
            ORDER BY CASE status
              WHEN 'submitting' THEN 0
              WHEN 'downloading' THEN 1
              WHEN 'pending' THEN 2
              WHEN 'failed' THEN 3
              WHEN 'paused' THEN 4
              WHEN 'cancelled' THEN 5
              WHEN 'completed' THEN 6
              ELSE 7
            END, updated_at DESC, id DESC
            LIMIT ?
            """,
            (max(1, min(500, int(limit or 200))),),
        ).fetchall()
    tasks: list[dict[str, Any]] = []
    for row in rows:
        item = row_to_dict(row)
        userdata = load_userdata(str(item.get("userdata_json") or ""))
        status = canonical_download_status(str(item.get("status") or ""))
        item["status"] = status
        item["phase"] = download_phase(str(item.get("phase") or status))
        item["status_text"] = download_status_text(status, str(item.get("provider_key") or item.get("provider") or ""))
        total_size = int(item.get("total_size") or 0)
        downloaded_size = int(item.get("downloaded_size") or 0)
        item["downloaded_size_text"] = human_size(downloaded_size)
        item["total_size_text"] = human_size(total_size)
        if status == "completed":
            item["progress"] = 100
            item["progress_text"] = str(item.get("progress_text") or "下载完成")
        elif status == "failed":
            item["progress"] = 0
            item["progress_text"] = item.get("last_error") or "失败"
        elif status == "cancelled":
            item["progress"] = 0
            item["progress_text"] = "已取消"
        elif status == "downloading" and total_size > 0:
            item["progress"] = min(99, max(1, int(downloaded_size * 100 / total_size)))
            item["progress_text"] = f"{item['downloaded_size_text']} / {item['total_size_text']}"
        elif status in ACTIVE_DOWNLOAD_STATUSES:
            item["progress"] = int(item.get("progress") or 0)
            item["progress_text"] = str(item.get("progress_text") or "-")
        item["display_title"] = _task_display_title(item, userdata)
        item["resource_title"] = item.get("target_name") or item.get("source_ref") or "-"
        item["entry_id"] = int(userdata.get("entry_id") or 0)
        item["episode_number"] = userdata.get("episode_number") or ""
        item["target_local_path"] = userdata.get("target_local_path") or ""
        item["active"] = status in ACTIVE_DOWNLOAD_STATUSES
        item["userdata"] = userdata
        tasks.append(item)
    return tasks


def download_overview(tasks: list[dict[str, Any]] | None = None) -> dict[str, int]:
    rows = tasks if tasks is not None else list_download_tasks()
    return {
        "total": len(rows),
        "active": sum(1 for item in rows if item.get("active")),
        "pending": sum(1 for item in rows if item.get("status") == "pending"),
        "failed": sum(1 for item in rows if item.get("status") == "failed"),
        "completed": sum(1 for item in rows if item.get("status") == "completed"),
    }
