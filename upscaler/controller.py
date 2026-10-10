"""In-process Uvicorn lifecycle. The Tk event loop never performs blocking I/O."""
import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import urllib.error
import urllib.request

import uvicorn

from .runtime import InstanceLock, configure

LOG = logging.getLogger("upscaler.desktop")


class NodeController:
    def __init__(self, root):
        self.root = root
        self.thread = None
        self.server = None
        self.state = "stopped"
        self.error = ""
        self.stop_requested = threading.Event()

    @property
    def alive(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, settings):
        if self.alive:
            return
        settings.validate(self.root)
        self.state, self.error = "starting", ""
        self.stop_requested.clear()
        self.thread = threading.Thread(target=self._run, args=(settings,), name="upscaler-service")
        self.thread.start()

    def _run(self, settings):
        from .engine import readiness
        listener = None
        try:
            with InstanceLock(self.root / "data/upscaler/node.lock"):
                token = configure(self.root, settings)
                # Recognize older CLI instances which did not yet use node.lock.
                request = urllib.request.Request(f"http://127.0.0.1:{settings.port}/health",
                    headers={"Authorization": "Bearer " + token})
                try:
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    with opener.open(request, timeout=0.5) as response:
                        if response.status == 200:
                            raise RuntimeError("检测到已运行的命令行节点，请先停止它，再点击启动服务。")
                except (urllib.error.URLError, TimeoutError, OSError):
                    pass
                ready = readiness()
                if not ready["ready"]:
                    raise RuntimeError(ready["error"])
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                if os.name == "nt":
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind((settings.host, settings.port))
                listener.listen(128)
                from . import server
                server.ROOT = self.root / "data/upscaler/tasks"
                self.server = uvicorn.Server(uvicorn.Config(server.app, host=settings.host, port=settings.port,
                    log_config=None, access_log=False, loop="asyncio", http="h11", ws="none"))

                async def serve():
                    task = asyncio.create_task(self.server.serve(sockets=[listener]))
                    while not task.done():
                        if self.stop_requested.is_set():
                            self.state = "stopping"
                            if self.server.started:
                                self.server.should_exit = True
                        elif self.server.started:
                            self.state = "running"
                        await asyncio.sleep(0.1)
                    await task

                LOG.info("启动节点 %s:%s · %s", settings.host, settings.port, ready["engine"])
                asyncio.run(serve())
                LOG.info("服务已停止；未完成任务保留，重新启动后从头处理。")
                self.state = "stopped"
        except (Exception, SystemExit) as exc:
            self.error = str(exc) or "服务启动失败，请查看日志"
            self.state = "error"
            LOG.exception("节点服务出错：%s", self.error)
        finally:
            if listener:
                listener.close()
            self.server = None

    def stop(self):
        if self.alive:
            self.state = "stopping"
            self.stop_requested.set()


def task_snapshot(root):
    from .server import LOCK

    tasks = []
    for path in (root / "data/upscaler/tasks").glob("*/state.json"):
        if not re.fullmatch(r"[a-f0-9]{32}", path.parent.name):
            continue
        try:
            with LOCK:
                data = json.loads(path.read_text("utf-8"))
                tasks.append({**data, "id": path.parent.name, "updated": path.stat().st_mtime})
        except (OSError, ValueError):
            continue
    order = {"running": 0, "queued": 1, "failed": 2, "cancelled": 3, "completed": 4}
    return sorted(tasks, key=lambda item: (order.get(item.get("state"), 9), -item["updated"]))


def machine_snapshot(root):
    result = {"free_gb": shutil.disk_usage(root).free / (1024 ** 3), "gpu": "使用引擎默认 GPU"}
    binary = shutil.which("nvidia-smi")
    if binary:
        try:
            response = subprocess.run([binary, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if response.returncode == 0:
                gpus = []
                for line in response.stdout.strip().splitlines():
                    fields = [field.strip() for field in line.split(",")]
                    if len(fields) == 5:
                        name, usage, used, total, temperature = fields
                        gpus.append(f"{name}  ·  占用 {usage}%  ·  显存 {used} / {total} MB  ·  {temperature}°C")
                if gpus:
                    result["gpu"] = "\n".join(gpus)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return result
