"""Exercise the native client against an isolated HTTP node and real 6B GPU model."""
import ctypes
import hashlib
import json
import socket
import sys
import threading
import time
import tkinter as tk
import uuid
from pathlib import Path
from unittest.mock import patch

import uvicorn
from PIL import ImageGrab

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))


def main():
    from upscaler.client_gui import ClientApp
    from upscaler.engine import probe, sha256
    from upscaler.runtime import Settings, configure, ensure_token

    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    artifacts = root / ".artifacts/upscaler-client-smoke" / uuid.uuid4().hex[:8]
    artifacts.mkdir(parents=True)
    source = root / ".artifacts/model-switch-smoke/source.mp4"
    if not source.is_file():
        raise FileNotFoundError("请先准备 .artifacts/model-switch-smoke/source.mp4 的 360p 短样例")
    original = sha256(source)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    configure(artifacts, Settings(host="127.0.0.1", port=port,
        engine=str(root / "data/upscaler/bin/realesrgan-ncnn-vulkan.exe"),
        model="realesrgan-x4plus-anime", batch_frames=24, process_threads=1, tile_size=256))
    # Import only after pointing this process at a private task directory.
    from upscaler import server
    node = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning"))
    node_thread = threading.Thread(target=node.run, daemon=True)
    node_thread.start()
    window = tk.Tk()
    app = ClientApp(window, artifacts / "client", artifacts, auto_connect=False)
    callback_errors = []
    window.report_callback_exception = lambda kind, value, tb: callback_errors.append(str(value))

    def pump(predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            window.update()
            if predicate():
                return
            time.sleep(0.03)
        raise AssertionError("GUI operation timed out: " + str(app.manager.snapshot()["jobs"]))

    def screenshot(name):
        window.lift()
        window.update()
        time.sleep(0.2)
        ImageGrab.grab(window=int(window.wm_frame(), 16)).save(artifacts / name)

    try:
        pump(lambda: node.started)
        app.url.set(f"http://127.0.0.1:{port}")
        app.token.set(ensure_token(artifacts))
        app.output.set(str(artifacts / "output"))
        app.height.set("1080p")
        app.connect_button.invoke()
        pump(lambda: not app.testing)
        assert "已连接" in app.connection.get(), app.connection.get()
        assert "6B" in app.connection.get()
        assert app.token_entry.cget("show")
        app.reveal_button.invoke()
        assert not app.token_entry.cget("show")
        app.reveal_button.invoke()
        with patch("upscaler.client_gui.filedialog.askopenfilenames", return_value=[str(source)]):
            app.choose_button.invoke()
        assert len(app.files) == 1
        started = time.monotonic()
        app.start_button.invoke()
        pump(lambda: app.manager.snapshot()["jobs"][0]["state"] in {"running", "error"}, timeout=60)
        assert app.manager.snapshot()["jobs"][0]["state"] == "running"
        screenshot("running.png")
        pump(lambda: app.manager.snapshot()["jobs"][0]["state"] in {"completed", "error"}
            and app.manager.active is None, timeout=150)
        job = app.manager.snapshot()["jobs"][0]
        assert job["state"] == "completed", job["message"]
        app._render()
        screenshot("completed.png")
        output = Path(job["destination"])
        info = probe(output)
        before = probe(source)
        video = next(s for s in info["streams"] if s["codec_type"] == "video")
        assert video["width"] == 1920 and video["height"] == 1080
        assert video["nb_frames"] == before["streams"][0]["nb_frames"]
        assert [s["codec_type"] for s in info["streams"]] == [s["codec_type"] for s in before["streams"]]
        assert sha256(source) == original
        assert sha256(output) == job["result_hash"]
        assert not list(server.ROOT.glob("*/state.json"))
        assert not callback_errors, callback_errors
        report = {"passed": True, "model": "Real-ESRGAN Anime 6B", "width": video["width"],
            "height": video["height"], "frames": video["nb_frames"], "seconds": round(time.monotonic() - started, 2),
            "original_preserved": True, "sha256_verified": True, "remote_cache_removed": True,
            "tk_callbacks": "passed", "output": str(output),
            "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        (artifacts / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        print(f"Screenshots: {artifacts}", flush=True)
    finally:
        app.manager.close()
        app.manager.thread.join(15)
        window.destroy()
        node.should_exit = True
        node_thread.join(30)
        assert not node_thread.is_alive(), "isolated test node did not stop"


if __name__ == "__main__":
    main()
