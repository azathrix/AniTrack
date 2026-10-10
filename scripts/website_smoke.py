"""Download one previously selected website episode into an isolated test library."""
import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / "backend"))
preview = root / "data/preview/config"
with sqlite3.connect(f"file:{(preview / 'anitrick.db').as_posix()}?mode=ro", uri=True) as source:
    candidates = source.execute("SELECT uri, details FROM download_tasks WHERE state='archived' ORDER BY created_at").fetchall()
    selected = next((item for item in candidates if json.loads(item[1]).get("builtin") and json.loads(item[1]).get("rule_id")), None)
    if not selected:
        raise SystemExit("No previously selected website episode available")
    rule = source.execute("SELECT document FROM rules WHERE id=?", (json.loads(selected[1])["rule_id"],)).fetchone()
fixture = root / "data/website-smoke" / uuid4().hex[:8]
fixture.mkdir(parents=True)
os.environ.update(ANITRICK_CONFIG_DIR=str(fixture / "config"), ANITRICK_ALLOWED_ROOTS=str(fixture),
                  ANITRICK_SCHEDULER="false", ANITRICK_RESOLVER_URL="http://127.0.0.1:8090",
                  ANITRICK_RESOLVER_TOKEN=(preview / "resolver.token").read_text("utf-8").strip())
if os.name == "nt":
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        os.environ["PATH"] = os.path.expandvars(winreg.QueryValueEx(key, "Path")[0]) + os.pathsep + os.environ["PATH"]


async def main():
    from app import db
    from app.jobs import run_job
    from app.models import DownloadTask, Episode, Job, Library, MediaFile, Rule, Work
    from app.schemas import DownloadInput
    from app.transfers import enqueue_download
    from sqlalchemy import select
    db.init_db()
    if "--quality-only" in sys.argv:
        from app.quality import inspect_media
        from app.resources import KazumiProvider
        media = await KazumiProvider(json.loads(rule[0])).resolve(selected[0])
        print(json.dumps(await inspect_media(media), ensure_ascii=False), flush=True)
        return
    (fixture / "downloads").mkdir()
    (fixture / "library").mkdir()
    with db.session() as session:
        db.set_setting(session, "storage", {"download_path": str(fixture / "downloads")})
        library = Library(name="网站实测", path=str(fixture / "library"), kind="tv")
        session.add(library)
        session.flush()
        work = Work(title="网站实测", kind="tv", confirmed=True, library_id=library.id)
        provider = Rule(name="实测规则", document=json.loads(rule[0]))
        session.add_all([work, provider])
        session.flush()
        session.add(Episode(work_id=work.id, season=1, number=1, title="实测", air_date="2020-01-01"))
        task, _ = enqueue_download(session, DownloadInput(origin="resource", work_id=work.id,
            library_id=library.id, season=1, episode=1, title="网站实测", uri=selected[0],
            resource_type="page", builtin=True, rule_id=provider.id))
        identity = task.id
        session.flush()
        job_id = session.scalar(select(Job.id).where(Job.kind == "download"))
    print("Starting isolated website download", flush=True)
    await run_job(job_id)
    with db.session() as session:
        task = session.get(DownloadTask, identity)
        print("Download state:", task.state, flush=True)
        if task.state not in {"completed", "ready_to_archive"}:
            raise RuntimeError("Website download did not complete; inspect isolated task diagnostics")
        archive = session.scalar(select(Job.id).where(Job.kind == "archive"))
    if not archive:
        raise RuntimeError("Download did not produce an archive job")
    await run_job(archive)
    with db.session() as session:
        task = session.get(DownloadTask, identity)
        assert task.state == "archived"
        media = session.scalar(select(MediaFile))
        assert Path(media.path).exists() and Path(media.path).with_suffix(".nfo").exists()
        print("PASS: website resolution, download, validation and archive; user media untouched", flush=True)


asyncio.run(main())
