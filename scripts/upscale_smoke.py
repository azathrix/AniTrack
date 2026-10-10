"""Real GPU + HTTP transfer + atomic writeback smoke, using an isolated two-second clip."""
import asyncio
import atexit
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / "backend"))
fixture = root / "data/upscale-smoke" / uuid4().hex[:8]
fixture.mkdir(parents=True, exist_ok=True)
os.environ.update(ANITRICK_CONFIG_DIR=str(fixture / "config"), ANITRICK_ALLOWED_ROOTS=str(fixture), ANITRICK_SCHEDULER="false")
if os.name == "nt":
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        os.environ["PATH"] = os.path.expandvars(winreg.QueryValueEx(key, "Path")[0]) + os.pathsep + os.environ["PATH"]


async def main():
    node_url = "http://127.0.0.1:8091"
    if "--isolated-node" in sys.argv:
        import httpx

        from upscaler.runtime import Settings, configure
        configure(root, Settings())
        node_url = "http://127.0.0.1:18092"
        child_env = {**os.environ, "UPSCALER_DATA": str(fixture / "node")}
        child = await asyncio.to_thread(subprocess.Popen, [sys.executable, "-m", "uvicorn", "upscaler.server:app", "--host", "127.0.0.1", "--port", "18092"],
            cwd=root, env=child_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        def stop_node():
            child.terminate()
            child.wait(timeout=10)
        atexit.register(stop_node)
        async with httpx.AsyncClient() as http:
            for _ in range(30):
                try:
                    response = await http.get(node_url + "/health", headers={"Authorization": "Bearer " + os.environ["UPSCALER_TOKEN"]})
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.5)
    from app import db, upscale
    from app.jobs import run_job
    from app.media import probe
    from app.models import Library, MediaFile, Work
    from app.paths import digest
    from app.security import encrypt
    source = fixture / "sample.mp4"
    demo = root / "data/upscaler/bin/onepiece_demo.mp4"
    subtitle = fixture / "sample.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:01,800\nAudio and subtitle preservation test\n", encoding="utf-8")
    await asyncio.to_thread(subprocess.run, ["ffmpeg", "-v", "error", "-y", "-i", str(demo), "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-i", str(subtitle), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0", "-t", "2", "-vf", "scale=960:540,setsar=1",
        "-c:v", "libx264", "-c:a", "aac", "-c:s", "mov_text", str(source)], check=True)
    before = await probe(source)
    original_hash = digest(source)
    db.init_db()
    with db.session() as session:
        library = Library(name="GPU 实测隔离样例", path=str(fixture), kind="tv")
        session.add(library)
        session.flush()
        work = Work(title="GPU 实测样例", library_id=library.id, confirmed=True)
        session.add(work)
        session.flush()
        media = MediaFile(path=str(source), library_id=library.id, work_id=work.id, season=1, episode=1,
            size=source.stat().st_size, mtime=source.stat().st_mtime, state="matched", media_info=before)
        session.add(media)
        session.flush()
        value = {"url": node_url, "height": 1080,
            "secrets": encrypt({"token": (root / "data/upscaler/node.token").read_text("utf-8").strip()})}
        db.set_setting(session, "upscale", value)
        identity = upscale.enqueue_files(session, [media], value)["job_ids"][0]
    await run_job(identity)
    with db.session() as session:
        from app.models import Job
        job = session.get(Job, identity)
        print(json.dumps({"state": job.state, "message": job.message, "result": job.result}, ensure_ascii=False))
        assert job.state == "completed", job.message
    after = await probe(source)
    upscale.validate_result(before, after, 1080)
    assert digest(source) != original_hash
    print("PASS: actual GPU 540p → 1080p, HTTP roundtrip, validation, atomic replacement; user media untouched")


asyncio.run(main())
