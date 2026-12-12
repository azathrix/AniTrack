"""Disposable real API server for browser tests. Never uses an existing user database."""
import asyncio
import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

import uvicorn
from app.providers import PROVIDERS
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse


def fixture_poster():
    def chunk(kind, body):
        return struct.pack("!I", len(body)) + kind + body + struct.pack("!I", zlib.crc32(kind + body))
    pixels = b"".join(b"\x00" + bytes([int(60 + y / 4), int(90 + y / 3), int(110 + y / 3)]) * 160 for y in range(240))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", 160, 240, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")

with tempfile.TemporaryDirectory(prefix="anitrick-e2e-") as temp:
    root = Path(temp)
    media = root / "media"
    shows = media / "shows" / "星河日记"
    shows.mkdir(parents=True)
    (media / "downloads").mkdir()
    (shows / "星河日记 S01E01.mkv").write_bytes(b"TEST FIXTURE - NOT PLAYABLE VIDEO")
    (shows / "tvshow.nfo").write_text('<tvshow><title>星河日记</title><year>2026</year><plot>端到端测试使用的虚构作品。</plot><uniqueid type="tmdb">9990001</uniqueid></tvshow>', encoding="utf-8")
    (shows / "poster.png").write_bytes(fixture_poster())
    for index, scope in enumerate(["desktop", "mobile"]):
        movies = media / f"movies-{scope}"
        movies.mkdir()
        title = f"月光列车-{scope}"
        (movies / f"{title}.mkv").write_bytes(b"MOVIE TEST FIXTURE - NOT PLAYABLE VIDEO")
        (movies / f"{title}.nfo").write_text(f'<movie><title>{title}</title><year>2026</year><uniqueid type="tmdb">{9990100 + index}</uniqueid></movie>', encoding="utf-8")
    season_metadata = {}

    class FixtureMetadata:
        """Only this disposable test process replaces the upstream metadata adapter."""
        async def detail(self, identity, kind="tv"):
            if str(identity) in season_metadata:
                return season_metadata[str(identity)]
            if str(identity).startswith("88"):
                return {"provider": "tmdb", "external_id": str(identity), "external_ids": {"tmdb": str(identity)},
                    "kind": kind, "title": f"影视录入-{identity}", "year": 2026, "poster": "", "seasons": [], "episodes": []}
            return {"provider": "tmdb", "external_id": str(identity), "kind": kind, "title": "星河日记",
                "year": 2026 if str(identity) == "9990001" else 1999, "poster": str(shows / "poster.png"),
                "overview": "固定测试作品资料。", "external_ids": {"tmdb": str(identity)},
                "seasons": [{"number": 1, "title": "第一季"}],
                "episodes": [{"season": 1, "number": n, "title": f"第 {n} 集", "air_date": "2020-01-01"} for n in [1, 2]]}

        async def search(self, query, kind="tv"):
            return [await self.detail("9990002", kind), await self.detail("9990001", kind)]
    PROVIDERS["tmdb"] = FixtureMetadata
    class FixtureBangumi:
        async def detail(self, identity, kind="tv"):
            return {"provider": "bangumi", "external_id": str(identity), "external_ids": {"bangumi": str(identity)},
                "kind": kind, "title": "星河日记 第二季", "related": [], "source_episodes": [
                    {"id": f"{identity}{n}", "number": n, "type": 0, "title": f"第二季第 {n} 集", "air_date": "2020-01-01"}
                    for n in (1, 2)]}

        async def search(self, query, kind="tv"):
            return []
    PROVIDERS["bangumi"] = FixtureBangumi
    os.environ.update(ANITRICK_CONFIG_DIR=str(root / "config"), ANITRICK_ALLOWED_ROOTS=str(media),
                      ANITRICK_RULE_CATALOG_URL="http://127.0.0.1:8099/fixtures/rules/index.json",
                      ANITRICK_STATIC_DIR=str(Path(__file__).resolve().parent.parent / "frontend" / "dist"))
    from app.config import settings
    settings.cache_clear()
    # Fixed media bytes are deliberately not playable. Only this disposable process
    # substitutes ffprobe; HTTP transfer, matching and archival use the real code.
    from unittest.mock import AsyncMock

    from app import bundled_rules, transfers
    from app import media as media_module
    from app.main import app
    shipped_rules = bundled_rules.documents()
    # Exercise the shipped catalogue and default installation without contacting
    # external sites during deterministic desktop/mobile tests.
    bundled_rules.documents = lambda: [{**d, "baseURL": f"http://127.0.0.1:8099/fixtures/vod/builtin-{i}",
        "referer": "http://127.0.0.1:8099/fixtures/play-page/vod"} for i, d in enumerate(shipped_rules)]
    transfers.probe = AsyncMock(return_value={"streams": [{"codec_type": "video"}]})
    media_module.probe = transfers.probe
    original_which = transfers.shutil.which
    transfers.shutil.which = lambda name: "fixture-ffprobe" if name == "ffprobe" else original_which(name)

    # Register before the SPA catch-all. These routes exist only in this test server.
    from fastapi import APIRouter
    fixtures = APIRouter()
    website_counts = {}

    @fixtures.post("/fixtures/season-identities/{scope}")
    def season_identities_fixture(scope: str):
        from app.db import session
        from app.providers import save_metadata
        suffix = ("1" if scope.startswith("desktop") else "2") + ("1" if scope.endswith("-parts") else "2" if scope.endswith("-cross") else "")
        first, second = "771" + suffix, "772" + suffix
        with session() as db:
            season_metadata["773" + suffix] = {"provider": "tmdb", "external_id": "773" + suffix,
                "external_ids": {"tmdb": "773" + suffix}, "kind": "tv", "title": f"季度身份-{scope}",
                "seasons": [{"number": n, "title": f"第 {n} 季", "external_ids": {"tmdb": f"774{suffix}{n}"}} for n in (1, 2)],
                "episodes": [{"season": n, "number": 1, "title": f"第 {n} 季开篇"} for n in (1, 2)]}
            work = save_metadata(db, season_metadata["773" + suffix])
            save_metadata(db, {"provider": "bangumi", "external_id": first, "external_ids": {"bangumi": first},
                "kind": "tv", "title": "第一季", "source_episodes": [],
                "related": [{"provider": "bangumi", "external_id": second, "relation": "续集"}]}, work.id, target_season=1)
            return {"work_id": work.id, "title": work.title, "first": first, "second": second, "suffix": suffix}

    @fixtures.post("/fixtures/download-pause/{scope}")
    def pause_download_fixture(scope: str):
        from uuid import uuid4

        from app.db import session, set_setting
        from app.models import Job, Library, Work
        from app.schemas import DownloadInput
        from app.transfers import enqueue_download
        from sqlalchemy import select
        label = f"暂停测试-{scope}-{uuid4().hex[:5]}"
        destination = media / label
        destination.mkdir()
        with session() as db:
            set_setting(db, "storage", {"download_path": str(media / "downloads")})
            library = Library(name=label, path=str(destination), kind="tv")
            db.add(library)
            db.flush()
            work = Work(title=label, confirmed=True, library_id=library.id)
            db.add(work)
            db.flush()
            tasks = []
            for episode in range(1, 4):
                task, _ = enqueue_download(db, DownloadInput(title=f"{label} · 第{episode}集", builtin=True,
                    uri=f"http://127.0.0.1:8099/fixtures/pause-video/{label}-{episode}.mp4",
                    work_id=work.id, library_id=library.id, season=1, episode=episode, origin="resource"))
                task.state = "paused"
                job = db.scalar(select(Job).where(Job.kind == "download", Job.payload["task_id"].as_string() == task.id))
                job.state = "paused"
                tasks.append({"id": task.id, "title": task.title})
            return {"work_id": work.id, "tasks": tasks}

    @fixtures.get("/fixtures/pause-video/{name}")
    async def pause_video_fixture(name: str, request: Request):
        data = bytes(range(256)) * 32768
        offset = int(request.headers.get("range", "bytes=0-").split("=")[1].rstrip("-"))
        async def content():
            for start in range(offset, len(data), 65536):
                await asyncio.sleep(0.05)
                yield data[start:start + 65536]
        headers = {"Content-Length": str(len(data) - offset), "ETag": '"pause-fixture"'}
        if "range" in request.headers:
            headers["Content-Range"] = f"bytes {offset}-{len(data) - 1}/{len(data)}"
        return StreamingResponse(content(), status_code=206 if "range" in request.headers else 200,
            headers=headers, media_type="video/mp4")

    @fixtures.post("/fixtures/playback/{scope}")
    def playback_fixture(scope: str):
        from app.db import session
        from app.models import Library, MediaFile, Rule, Work
        folder = media / "playable"
        folder.mkdir(exist_ok=True)
        video = folder / "sample.mp4"
        if not video.exists():
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                return JSONResponse({"detail": "Playback tests require FFmpeg on PATH"}, status_code=503)
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "15", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", "-g", "24", "-c:a", "aac", "-movflags", "+faststart", str(video)], check=True, timeout=30)
            subprocess.run([ffmpeg, "-v", "error", "-i", str(video), "-c", "copy", "-hls_time", "1", "-hls_list_size", "0",
                "-hls_segment_filename", str(folder / "part%02d.ts"), str(folder / "index.m3u8")], check=True, timeout=30)
        with session() as db:
            from uuid import uuid4
            local_folder = folder / f"local-{scope}-{uuid4().hex[:8]}"
            local_folder.mkdir()
            library = Library(name=f"播放-{scope}", path=str(local_folder), kind="tv")
            db.add(library)
            db.flush()
            work = Work(title=f"播放测试-{scope}", confirmed=True, library_id=library.id)
            db.add(work)
            db.flush()
            for season in [1, 2]:
                # Different real paths exercise file/season switching without mocking video APIs.
                target = local_folder / f"S{season}E1.mp4"
                shutil.copyfile(video, target)
                db.add(MediaFile(path=str(target), work_id=work.id, library_id=library.id, season=season, episode=1,
                    state="matched", size=target.stat().st_size, mtime=target.stat().st_mtime))
            document = rule_document(f"播放来源-{scope}")
            document["searchURL"] = f"/fixtures/play-search/{scope}?q=@keyword"
            rule = Rule(name=document["name"], document=document)
            db.add(rule)
            db.flush()
            return {"work_id": work.id, "library_id": library.id, "title": work.title, "source": rule.name, "rule_id": rule.id,
                "page": f"http://127.0.0.1:8099/fixtures/play-show/{scope}"}

    @fixtures.get("/fixtures/play-search/{scope}")
    def playback_search(scope: str):
        return Response(f'<article><a href="/fixtures/play-show/{scope}">播放测试-{scope}</a></article>', media_type="text/html")

    @fixtures.get("/fixtures/vod/{scope}")
    def vod_fixture(scope: str, ids: str = "", pg: int = 1, wd: str = ""):
        base = "http://127.0.0.1:8099"
        if ids:
            if scope.startswith("library-"):
                play_url = f"正片${base}/fixtures/play-media/sample.mp4?item={scope}-{ids}#预告${base}/fixtures/play-media/sample.mp4?trailer=1" if int(ids) % 2 == 0 else f"第02集${base}/fixtures/play-media/sample.mp4?item={scope}-{ids}-2#第01集${base}/fixtures/play-media/sample.mp4?item={scope}-{ids}-1"
                return {"code": 1, "list": [{"vod_id": ids, "vod_play_from": "高清", "vod_play_url": play_url}]}
            return {"code": 1, "list": [{"vod_id": ids, "vod_play_from": "高清$$$备用",
                "vod_play_url": f"第02集${base}/fixtures/play-media/index.m3u8#第01集${base}/fixtures/play-media/sample.mp4$$$正片${base}/fixtures/play-media/sample.mp4"}]}
        rows = [{"vod_id": i, "vod_name": f"影视-{scope}-{i:02d}", "type_name": "欧美剧" if i % 2 else "科幻片",
                 "vod_pic": f"{base}/fixtures/vod-poster"} for i in range(1, 23)]
        return {"code": 1, "pagecount": 2, "list": rows[(pg - 1) * 20:pg * 20]}

    @fixtures.post("/fixtures/vod-library/{scope}")
    def vod_library_fixture(scope: str):
        from app.db import session, set_setting
        from app.models import Library, Rule
        playback_fixture(scope)
        with session() as db:
            libraries = {}
            for kind in ["tv", "movie"]:
                folder = media / f"vod-{scope}-{kind}"
                folder.mkdir(exist_ok=True)
                library = Library(name=f"影视-{scope}-{kind}", path=str(folder), kind=kind)
                db.add(library)
                db.flush()
                libraries[kind] = library.id
            rule = Rule(name=f"影视录入-{scope}", document={"provider": "maccms", "name": f"影视录入-{scope}",
                "baseURL": f"http://127.0.0.1:8099/fixtures/vod/library-{scope}", "referer": "http://127.0.0.1:8099/fixtures/play-page/vod"})
            db.add(rule)
            set_setting(db, "storage", {"download_path": str(media / "downloads")})
            db.flush()
            return {"rule_id": rule.id, "name": rule.name, "libraries": libraries}

    @fixtures.get("/fixtures/vod-poster")
    def vod_poster():
        return Response(fixture_poster(), media_type="image/png")

    @fixtures.get("/fixtures/play-show/{scope}")
    def playback_show(scope: str):
        return Response('<section><a href="/fixtures/play-page/mp4">第1集</a><a href="/fixtures/play-page/hls">第2集</a></section>', media_type="text/html")

    @fixtures.get("/fixtures/play-page/{kind}")
    def playback_page(kind: str):
        suffix = "sample.mp4" if kind == "mp4" else "index.m3u8"
        return Response(f'<video src="http://127.0.0.1:8099/fixtures/play-media/{suffix}"></video>', media_type="text/html")

    @fixtures.api_route("/fixtures/play-media/{name}", methods=["GET", "HEAD"])
    def playback_media(name: str, request: Request):
        if not request.headers.get("referer", "").startswith("http://127.0.0.1:8099/fixtures/play-page/"):
            return Response(status_code=403)
        folder = (media / "playable").resolve()
        target = (folder / name).resolve()
        if target.parent != folder or target.suffix not in {".mp4", ".m3u8", ".ts"} or not target.is_file():
            return Response(status_code=404)
        return FileResponse(target)

    @fixtures.post("/fixtures/website/{scope}")
    def website_fixture(scope: str):
        from app.db import session, set_setting
        from app.models import Library, Rule, Season, Work
        folder = media / f"website-{scope}"
        folder.mkdir(exist_ok=True)
        website_counts[scope] = 2
        with session() as db:
            library = Library(name=f"网站媒体库-{scope}", path=str(folder), kind="tv")
            db.add(library)
            db.flush()
            work = Work(title=f"网站新番-{scope}", kind="tv", confirmed=True, library_id=library.id)
            db.add(work)
            db.flush()
            db.add(Season(work_id=work.id, number=1, title="第一季"))
            document = rule_document(f"网站来源-{scope}")
            document["searchURL"] = f"/fixtures/site-search/{scope}?q=@keyword"
            rule = Rule(name=document["name"], document=document)
            broken = Rule(name=f"失效来源-{scope}", document={**document, "searchURL": "/fixtures/site-error"})
            db.add_all([rule, broken])
            set_setting(db, "storage", {"download_path": str(media / "downloads")})
            db.flush()
            return {"work_id": work.id, "library_id": library.id, "title": work.title, "source": rule.name}

    @fixtures.post("/fixtures/episode-actions/{scope}")
    def episode_actions_fixture(scope: str):
        from app.db import session
        from app.models import DownloadTask, Episode, MediaFile, Rule, Season
        from app.schemas import WebsiteInput
        from app.source_library import save_website_source
        from sqlalchemy import select
        data = website_fixture(scope)
        website_counts[scope] = 4
        with session() as db:
            rule = db.scalar(select(Rule).where(Rule.name == data["source"]))
            for number in (2, 3):
                db.add(Season(work_id=data["work_id"], number=number, title=f"第 {number} 季"))
            for season, number in ((1, 1), (1, 2), (1, 3), (1, 4), (2, 1)):
                db.add(Episode(work_id=data["work_id"], season=season, number=number, title=f"第{number}集", air_date="2020-01-01"))
            for season, episode, name in ((1, 1, "episode-1.mkv"), (None, None, "unclassified.mkv")):
                path = media / f"website-{scope}" / name
                path.write_bytes(b"TEST FIXTURE - NOT PLAYABLE VIDEO")
                item = MediaFile(work_id=data["work_id"], library_id=data["library_id"], path=str(path), season=season, episode=episode, state="organized", size=path.stat().st_size, mtime=path.stat().st_mtime)
                db.add(item)
                db.flush()
                if episode == 1:
                    data["file_id"] = item.id
            task = DownloadTask(work_id=data["work_id"], library_id=data["library_id"], season=1, episode=3, state="paused", title="第三集下载任务", uri="https://example.invalid/episode-3", resource_key=f"episode-actions:{scope}")
            db.add(task)
            db.flush()
            for season in (1, 2):
                save_website_source(db, WebsiteInput(work_id=data["work_id"], library_id=data["library_id"], rule_id=rule.id, source=f"http://127.0.0.1:8099/fixtures/site-show/{scope}", season=season))
            return {**data, "task_id": task.id, "rule_id": rule.id}

    @fixtures.get("/fixtures/site-search/{scope}")
    def site_search(scope: str):
        return Response(f'<article><a href="/fixtures/site-show/{scope}">网站新番-{scope}</a></article>', media_type="text/html")

    @fixtures.get("/fixtures/site-error")
    def site_error():
        return Response("fixture unavailable", status_code=503)

    @fixtures.get("/fixtures/site-show/{scope}")
    def site_show(scope: str):
        return Response('<section>' + ''.join(f'<a href="/fixtures/site-play/{scope}/{n}">第{n}集</a>'
            for n in range(website_counts[scope], 0, -1)) + '<a href="/unknown">预告</a></section>', media_type="text/html")

    @fixtures.post("/fixtures/site-update/{scope}")
    def site_update(scope: str):
        website_counts[scope] += 1
        return {"episodes": website_counts[scope]}

    @fixtures.get("/fixtures/site-play/{scope}/{episode}")
    def site_play(scope: str, episode: int):
        return Response(f'<video src="http://127.0.0.1:8099/fixtures/video-{scope}-{episode}.mp4"></video>', media_type="text/html")

    @fixtures.get("/fixtures/video-{scope}-{episode}.mp4")
    def site_video(scope: str, episode: int):
        return Response(b"FIXTURE MEDIA BYTES" * 1000, media_type="video/mp4")

    @fixtures.get("/fixtures/rss")
    def rss():
        return Response('<rss version="2.0"><channel><title>固定资源</title><item><title>星河日记 - 02 [1080p]</title><enclosure url="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" type="application/x-bittorrent" /></item></channel></rss>', media_type="application/rss+xml")

    @fixtures.post("/fixtures/jsonrpc")
    def offline_downloader():
        return JSONResponse({"detail": "fixture offline"}, status_code=503)

    @fixtures.post("/fixtures/failed-torrent/{scope}")
    def failed_torrent(scope: str):
        if scope not in {"desktop", "mobile"}:
            return JSONResponse({"detail": "unknown fixture"}, status_code=400)
        import base64

        from app.db import session
        from app.models import Downloader, DownloadTask, Job
        from app.resources import resource_key
        name = f"uploaded-{scope}.mkv"
        uri = "torrent:" + base64.b64encode(f"d4:infod4:name{len(name)}:{name}ee".encode()).decode()
        with session() as db:
            downloader = Downloader(name=f"种子测试-{scope}", kind="qbittorrent", url="http://127.0.0.1:8099/fixtures")
            task = DownloadTask(uri=uri, title=name + ".torrent", resource_key=resource_key(uri), state="failed",
                error="请选择下载器；HTTP 直链需要 aria2", details={"resource_type": "auto", "origin": "manual"})
            db.add_all([downloader, task])
            db.flush()
            db.add(Job(kind="download", payload={"task_id": task.id}, state="failed"))
            return {"id": task.id, "downloader_id": downloader.id, "title": task.title}

    @fixtures.get("/fixtures/rules/index.json")
    def rule_index():
        return [{"name": "固定规则", "version": "1.0", "lastUpdate": 1758092260000}]

    @fixtures.get("/fixtures/rules/{name}.json")
    def rule_document(name: str):
        return {"name": name, "version": "1.0", "baseURL": "http://127.0.0.1:8099",
                "searchURL": "/fixtures/search?q=@keyword", "searchList": "//article", "searchName": "//a",
                "searchResult": "//a", "chapterRoads": "//section", "chapterResult": "//a"}

    @fixtures.post("/fixtures/review-groups/{scope}")
    def review_groups(scope: str):
        if scope not in {"desktop", "mobile"}:
            return JSONResponse({"detail": "unknown fixture"}, status_code=400)
        from app.db import session
        from app.models import Library, MediaFile, Work, now
        folder = media / f"groups-{scope}"
        folder.mkdir(exist_ok=True)
        title = f"长篇测试-{scope}"
        with session() as db:
            library = Library(name=title, path=str(folder), last_scan=now())
            db.add(library)
            db.flush()
            work = Work(title=title, kind="tv", library_id=library.id)
            other = Work(title=f"另一作品-{scope}", kind="tv", library_id=library.id)
            db.add_all([work, other])
            db.flush()
            episodes = [(work, season, episode, "unmatched") for season in [1, 2] for episode in range(1, 151)]
            episodes += [(work, 0, 1, "unmatched"), (work, None, 1, "unmatched"), (work, 3, 1, "organized"), (other, 1, 1, "unmatched")]
            for item, season, episode, state in episodes:
                path = folder / f"{item.title} S{season}E{episode}.mkv"
                path.write_bytes(b"GROUP SELECTION FIXTURE")
                db.add(MediaFile(path=str(path), library_id=library.id, work_id=item.id, season=season, episode=episode,
                    size=path.stat().st_size, mtime=path.stat().st_mtime, state=state, parsed={"title": item.title}))
        return {"title": title, "count": 302}

    @fixtures.post("/fixtures/season-mapping/{scope}")
    def season_mapping_fixture(scope: str):
        from uuid import uuid4

        from app.db import session
        from app.models import Library, MediaFile, Work
        folder = media / f"seasons-{scope}-{uuid4().hex[:8]}"
        folder.mkdir()
        with session() as db:
            library = Library(name=f"季集测试-{scope}", path=str(folder))
            db.add(library)
            db.flush()
            work = Work(title=f"季集测试-{scope}", confirmed=True, library_id=library.id)
            db.add(work)
            db.flush()
            for season, year in [("第一", 2017), ("第二", 2019), ("第三", 2020)]:
                for episode in range(1, 5):
                    path = folder / "星河日记" / f"{season}季 ({year}) 全4集 4K" / f"{episode:02d}.mkv"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"season mapping fixture")
                    db.add(MediaFile(path=str(path), library_id=library.id, work_id=work.id,
                        season=1, episode=episode, state="matched", size=path.stat().st_size, mtime=path.stat().st_mtime,
                        parsed={"manual_mapping": True}))
            return {"work_id": work.id, "title": work.title}

    @fixtures.post("/fixtures/upscale/{scope}")
    def upscale_fixture(scope: str):
        if scope not in {"desktop", "mobile"}:
            return JSONResponse({"detail": "unknown fixture"}, status_code=400)
        from app.db import session
        from app.models import Library, MediaFile, Work, Season, now
        from uuid import uuid4
        folder = media / f"upscale-{scope}-{uuid4().hex[:8]}"
        folder.mkdir(exist_ok=True)
        with session() as db:
            library = Library(name=f"超分测试-{scope}", path=str(folder), last_scan=now())
            db.add(library)
            db.flush()
            work = Work(title=f"超分测试-{scope}", kind="tv", confirmed=True, library_id=library.id)
            db.add(work)
            db.flush()
            for season in [1, 2]:
                db.add(Season(work_id=work.id, number=season))
                for episode in [1, 2]:
                    path = folder / f"S{season}E{episode}.mp4"
                    path.write_bytes(b"upscale-ui-fixture")
                    height = 1080 if season == 2 and episode == 2 else 540
                    db.add(MediaFile(path=str(path), library_id=library.id, work_id=work.id, season=season, episode=episode,
                        state="organized", size=path.stat().st_size, mtime=path.stat().st_mtime,
                        media_info={"streams": [{"codec_type": "video", "width": height * 16 // 9, "height": height}]}))
            return {"work_id": work.id, "title": work.title}

    app.router.routes[0:0] = fixtures.routes
    uvicorn.run(app, host="127.0.0.1", port=8099)
