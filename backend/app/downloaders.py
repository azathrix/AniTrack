import asyncio
import base64
from typing import Protocol

from .network import client
from .security import decrypt


class DownloaderAdapter(Protocol):
    async def tasks(self) -> list[dict]: ...
    async def add(self, uri: str, options: dict) -> str: ...
    async def action(self, identity: str, action: str, **kwargs): ...
    async def configuration(self, changes: dict | None = None) -> dict: ...


class BaseAdapter:
    def __init__(self, downloader):
        self.config = downloader.options
        self.secret = decrypt(downloader.credentials)
        self.url = downloader.url.rstrip("/")
        self.http = None

    async def __aenter__(self):
        self.http = client(internal=True)
        return self

    async def __aexit__(self, *_):
        await self.http.aclose()


class QBittorrent(BaseAdapter):
    async def __aenter__(self):
        await super().__aenter__()
        try:
            response = await self.http.post(self.url + "/api/v2/auth/login",
                data={"username": self.secret.get("username", ""), "password": self.secret.get("password", "")},
                headers={"Referer": self.url})
            response.raise_for_status()
            if response.text.strip() != "Ok.":
                raise ValueError("qBittorrent 登录失败，请检查账号密码与 WebUI 地址")
            version = await self.http.get(self.url + "/api/v2/app/version")
            version.raise_for_status()
            self.major = int(version.text.lstrip("v").split(".")[0])
            return self
        except Exception:
            await self.http.aclose()
            raise

    async def request(self, endpoint, data=None):
        response = await self.http.request("POST" if data is not None else "GET", self.url + "/api/v2/" + endpoint,
            data=data, headers={"Referer": self.url})
        response.raise_for_status()
        return response.json() if response.content and response.headers.get("content-type", "").startswith("application/json") else response.text

    async def tasks(self):
        result = []
        for item in await self.request("torrents/info"):
            complete = item["progress"] >= 1
            state = "failed" if item["state"] in {"error", "missingFiles", "unknown"} else "completed" if complete else "paused" if item["state"].startswith(("paused", "stopped")) else "downloading"
            result.append({"id": item["hash"], "name": item["name"], "progress": item["progress"], "state": state,
                "speed": item.get("dlspeed", 0), "eta": item.get("eta"), "complete": complete,
                "ratio": item.get("ratio", 0), "seed_seconds": item.get("seeding_time", 0),
                "save_path": item.get("save_path", ""), "content_path": item.get("content_path", ""),
                "size": item.get("size", 0), "tags": item.get("tags", ""), "raw_state": item["state"]})
        return result

    async def add(self, uri, options):
        tag = "anitrick-" + options["task_id"]
        existing = next((t for t in await self.request("torrents/info") if tag in t.get("tags", "").split(", ")), None)
        if existing:
            return existing["hash"]
        data = {"savepath": self.config.get("save_path", ""), "category": self.config.get("category", "anitrick"), "tags": tag,
                "stopped" if self.major >= 5 else "paused": "true" if options.get("paused") else "false"}
        if self.config.get("archive_policy") == "seed":
            data.update(ratioLimit=self.config.get("seed_ratio", 1),
                        seedingTimeLimit=self.config.get("seed_minutes") or -1)
        if uri.startswith("torrent:"):
            response = await self.http.post(self.url + "/api/v2/torrents/add", data=data,
                files={"torrents": ("download.torrent", base64.b64decode(uri[8:]), "application/x-bittorrent")})
            response.raise_for_status()
        else:
            await self.request("torrents/add", {**data, "urls": uri})
        for _ in range(10):
            tasks = await self.request("torrents/info")
            found = next((t for t in tasks if tag in t.get("tags", "").split(", ")), None)
            if found:
                return found["hash"]
            await asyncio.sleep(0.3)
        raise ValueError("下载器未返回任务；可能存在相同资源，请在任务列表接管已有任务")

    async def files(self, identity):
        response = await self.http.get(self.url + "/api/v2/torrents/files", params={"hash": identity})
        response.raise_for_status()
        return [{"index": f.get("index", i), "name": f["name"], "size": f["size"], "progress": f["progress"], "selected": f["priority"] > 0} for i, f in enumerate(response.json())]

    async def action(self, identity, action, **kwargs):
        endpoint = {"pause": "stop" if self.major >= 5 else "pause", "resume": "start" if self.major >= 5 else "resume", "remove": "delete", "recheck": "recheck"}.get(action)
        if action == "select":
            files = await self.files(identity)
            selected = set(kwargs["indices"])
            for priority, indices in [(1, selected), (0, {f["index"] for f in files} - selected)]:
                if indices:
                    await self.request("torrents/filePrio", {"hash": identity, "id": "|".join(map(str, indices)), "priority": priority})
            return
        if not endpoint:
            raise ValueError("不支持的下载器操作")
        await self.request("torrents/" + endpoint, {"hashes": identity, **({"deleteFiles": "false"} if action == "remove" else {})})

    async def configuration(self, changes=None):
        import json
        allowed = {"dl_limit", "up_limit", "max_active_downloads", "max_active_torrents", "max_connec", "save_path", "max_ratio", "max_seeding_time"}
        if changes is not None:
            if not set(changes) <= allowed:
                raise ValueError("包含不支持修改的设置")
            await self.request("app/setPreferences", {"json": json.dumps(changes)})
        data = await self.request("app/preferences")
        return {k: v for k, v in data.items() if k in allowed}


class Transmission(BaseAdapter):
    async def __aenter__(self):
        await super().__aenter__()
        self.http.auth = (self.secret.get("username", ""), self.secret.get("password", ""))
        self.modern = False
        self.rpc_url = self.url if self.url.endswith("/rpc") else self.url + "/transmission/rpc"
        try:
            try:
                data = await self.rpc("session-get")
                self.modern = data.get("rpc-version", 0) >= 18
            except (ValueError, KeyError):
                self.modern = True
                await self.rpc("session-get")
            return self
        except Exception:
            await self.http.aclose()
            raise

    async def rpc(self, method, arguments=None):
        args = arguments or {}
        if self.modern:
            args = {k.replace("-", "_"): [f.replace("-", "_") for f in v] if k == "fields" else v for k, v in args.items()}
            body = {"jsonrpc": "2.0", "id": 1, "method": method.replace("-", "_"), "params": args}
        else:
            body = {"method": method, "arguments": args}
        for _ in range(2):
            response = await self.http.post(self.rpc_url, json=body)
            if response.status_code == 409:
                self.http.headers["X-Transmission-Session-Id"] = response.headers["X-Transmission-Session-Id"]
                continue
            response.raise_for_status()
            result = response.json()
            if self.modern:
                if result.get("error"):
                    raise ValueError(str(result["error"]))
                return result["result"]
            if result.get("result") != "success":
                raise ValueError(str(result.get("result")))
            return result.get("arguments", {})
        raise ValueError("Transmission 会话校验失败")

    async def tasks(self):
        fields = ["hashString", "name", "percentDone", "status", "rateDownload", "eta", "uploadRatio", "secondsSeeding", "downloadDir", "totalSize", "errorString"]
        if self.modern:
            fields = ["hash_string", "name", "percent_done", "status", "rate_download", "eta", "upload_ratio", "seconds_seeding", "download_dir", "total_size", "error_string"]
        data = await self.rpc("torrent-get", {"fields": fields})
        result = []
        for row in data.get("torrents", []):
            def get(old, new):
                return row.get(new if self.modern else old)
            complete = (get("percentDone", "percent_done") or 0) >= 1
            error = get("errorString", "error_string")
            result.append({"id": get("hashString", "hash_string"), "name": row["name"], "progress": get("percentDone", "percent_done"),
                "state": "failed" if error else "completed" if complete else "paused" if row["status"] == 0 else "downloading",
                "complete": complete, "speed": get("rateDownload", "rate_download"), "eta": row.get("eta"),
                "ratio": get("uploadRatio", "upload_ratio"), "seed_seconds": get("secondsSeeding", "seconds_seeding"),
                "save_path": get("downloadDir", "download_dir"), "size": get("totalSize", "total_size"), "error": error})
        return result

    async def add(self, uri, options):
        args = {"metainfo": uri[8:]} if uri.startswith("torrent:") else {"filename": uri}
        args["paused"] = options.get("paused", False)
        if self.config.get("save_path"):
            args["download-dir"] = self.config["save_path"]
        response = await self.rpc("torrent-add", args)
        if response.get("torrent_duplicate") or response.get("torrent-duplicate"):
            raise ValueError("下载器已有相同资源，请在全部任务中明确接管该任务")
        added = response.get("torrent_added") or response.get("torrent-added")
        identity = added.get("hash_string") or added["hashString"]
        if self.config.get("archive_policy") == "seed":
            await self.rpc("torrent-set", {"ids": [identity],
                "seed_ratio_mode" if self.modern else "seedRatioMode": 1,
                "seed_ratio_limit" if self.modern else "seedRatioLimit": self.config.get("seed_ratio", 1),
                "seed_idle_mode" if self.modern else "seedIdleMode": 2})
        return identity

    async def files(self, identity):
        data = await self.rpc("torrent-get", {"ids": [identity], "fields": ["files", "file_stats" if self.modern else "fileStats"]})
        if not data.get("torrents"):
            return []
        row = data["torrents"][0]
        stats = row.get("file_stats") or row.get("fileStats", [])
        return [{"index": i, "name": f["name"], "size": f["length"], "progress": (f.get("bytes_completed") or f.get("bytesCompleted", 0)) / max(f["length"], 1), "selected": stats[i]["wanted"] if len(stats) > i else True} for i, f in enumerate(row["files"])]

    async def action(self, identity, action, **kwargs):
        if action == "select":
            files = await self.files(identity)
            indices = kwargs["indices"]
            await self.rpc("torrent-set", {"ids": [identity], "files-wanted": indices, "files-unwanted": [f["index"] for f in files if f["index"] not in indices]})
            return
        method = {"pause": "torrent-stop", "resume": "torrent-start", "remove": "torrent-remove", "recheck": "torrent-verify"}.get(action)
        if not method:
            raise ValueError("不支持的下载器操作")
        await self.rpc(method, {"ids": [identity], **({"delete-local-data": False} if action == "remove" else {})})

    async def configuration(self, changes=None):
        allowed = {"speed-limit-down", "speed-limit-down-enabled", "speed-limit-up", "speed-limit-up-enabled", "download-queue-size", "download-queue-enabled", "seedRatioLimit", "seedRatioLimited", "download-dir"}
        if self.modern:
            allowed = {"speed_limit_down", "speed_limit_down_enabled", "speed_limit_up", "speed_limit_up_enabled", "download_queue_size", "download_queue_enabled", "seed_ratio_limit", "seed_ratio_limited", "download_dir"}
        if changes is not None:
            if not set(changes) <= allowed:
                raise ValueError("包含不支持修改的设置")
            await self.rpc("session-set", changes)
        data = await self.rpc("session-get")
        return {k: v for k, v in data.items() if k in allowed}


class Aria2(BaseAdapter):
    async def rpc(self, method, params=None):
        token = self.secret.get("token", "")
        response = await self.http.post(self.url if self.url.endswith("/jsonrpc") else self.url + "/jsonrpc",
            json={"jsonrpc": "2.0", "id": "anitrick", "method": "aria2." + method, "params": (["token:" + token] if token else []) + (params or [])})
        response.raise_for_status()
        data = response.json()
        if data.get("error"):
            raise ValueError(data["error"].get("message", "aria2 请求失败"))
        return data["result"]

    async def tasks(self):
        rows = await self.rpc("tellActive") + await self.rpc("tellWaiting", [0, 1000]) + await self.rpc("tellStopped", [0, 1000])
        result = []
        for row in rows:
            if row.get("followedBy"):
                continue
            files = row.get("files", [])
            complete = row["status"] == "complete" or (int(row.get("totalLength", 0)) > 0 and row.get("completedLength") == row.get("totalLength"))
            result.append({"id": row["gid"], "name": row.get("bittorrent", {}).get("info", {}).get("name") or (files[0]["path"].replace("\\", "/").rsplit("/", 1)[-1] if files else row["gid"]),
                "progress": int(row.get("completedLength", 0)) / max(int(row.get("totalLength", 0)), 1),
                "state": "failed" if row["status"] == "error" else "cancelled" if row["status"] == "removed" else "completed" if complete else {"active": "downloading"}.get(row["status"], row["status"]),
                "complete": complete,
                "speed": int(row.get("downloadSpeed", 0)), "save_path": row.get("dir", ""), "size": int(row.get("totalLength", 0)),
                "ratio": int(row.get("uploadLength", 0)) / max(int(row.get("totalLength", 0)), 1), "error": row.get("errorMessage", ""), "following": row.get("following")})
        return result

    async def add(self, uri, options):
        config = {"gid": options["task_id"][:16], "dir": self.config.get("save_path") or "/downloads", "pause": "true" if options.get("paused") else "false"}
        if self.config.get("archive_policy") == "seed":
            config["seed-ratio"] = str(self.config.get("seed_ratio", 1))
        headers = options.get("headers", {})
        if headers:
            config["header"] = [f"{k}: {v}" for k, v in headers.items()]
        if uri.startswith("torrent:"):
            return await self.rpc("addTorrent", [uri[8:], [], config])
        return await self.rpc("addUri", [[uri], config])

    async def files(self, identity):
        return [{"index": int(f["index"]), "name": f["path"], "size": int(f["length"]), "progress": int(f["completedLength"]) / max(int(f["length"]), 1), "selected": f.get("selected") == "true"} for f in await self.rpc("getFiles", [identity])]

    async def action(self, identity, action, **kwargs):
        if action == "select":
            await self.rpc("changeOption", [identity, {"select-file": ",".join(map(str, kwargs["indices"]))}])
        elif action == "remove":
            status = await self.rpc("tellStatus", [identity, ["status"]])
            if status["status"] not in {"complete", "error", "removed"}:
                await self.rpc("remove", [identity])
            await self.rpc("removeDownloadResult", [identity])
        elif action in {"pause", "resume"}:
            status = await self.rpc("tellStatus", [identity, ["status"]])
            if status["status"] not in {"complete", "error", "removed"}:
                await self.rpc("pause" if action == "pause" else "unpause", [identity])
        else:
            raise ValueError("aria2 不支持该操作")

    async def configuration(self, changes=None):
        allowed = {"max-concurrent-downloads", "max-overall-download-limit", "max-overall-upload-limit", "max-download-limit", "max-upload-limit", "split", "dir", "seed-ratio", "seed-time"}
        if changes is not None:
            if not set(changes) <= allowed:
                raise ValueError("包含不支持修改的设置")
            await self.rpc("changeGlobalOption", [{k: str(v) for k, v in changes.items()}])
        data = await self.rpc("getGlobalOption")
        return {k: v for k, v in data.items() if k in allowed}


ADAPTERS = {"qbittorrent": QBittorrent, "transmission": Transmission, "aria2": Aria2}


def adapter(downloader):
    return ADAPTERS[downloader.kind](downloader)


def capabilities(kind):
    return {"magnet": True, "torrent": True, "http": kind == "aria2", "file_selection": True,
        "recheck": kind != "aria2", "configuration": True, "seed_time": kind != "aria2"}
