"""Exercise actual Tk controls and HTTP lifecycle with isolated settings/tasks."""
import ctypes
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

import httpx
from PIL import ImageGrab

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))


def main():
    import tkinter as tk
    from upscaler.desktop import DesktopApp
    from upscaler.runtime import Settings

    if os.name == "nt":
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="anitrick-desktop-") as temporary:
        isolated = Path(temporary)
        Settings(host="127.0.0.1", port=port,
            engine=str(root / "data/upscaler/bin/realesrgan-ncnn-vulkan.exe")).save(isolated)
        window = tk.Tk()
        app = DesktopApp(window, isolated)
        errors = []

        def pump(predicate, timeout=10):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                window.update()
                if predicate():
                    return
                time.sleep(0.05)
            raise AssertionError("GUI operation timed out")

        window.report_callback_exception = lambda kind, value, tb: errors.append(str(value))
        try:
            window.update()
            app.start_button.invoke()
            pump(lambda: app.controller.state in {"running", "error"})
            assert app.controller.state == "running", app.controller.error
            pump(lambda: "运行中" in app.status_label.cget("text"))
            with httpx.Client(trust_env=False) as client:
                response = client.get(f"http://127.0.0.1:{port}/health", headers={"Authorization": "Bearer " + app.token})
                assert response.json()["ready"], response.text
            assert str(app.start_button.cget("state")) == "disabled"
            assert str(app.stop_button.cget("state")) == "normal"
            app.copy(app.address.get(), "测试复制地址")
            assert window.clipboard_get() == f"http://127.0.0.1:{port}"
            app.reveal_button.invoke()
            assert app.token_entry.cget("show") == ""
            app.reveal_button.invoke()
            assert app.token_entry.cget("show") != ""
            artifact = root / ".artifacts/upscaler-desktop.png"
            artifact.parent.mkdir(exist_ok=True)
            window.lift()
            window.update()
            time.sleep(0.3)
            ImageGrab.grab(bbox=(window.winfo_rootx(), window.winfo_rooty(),
                window.winfo_rootx() + window.winfo_width(), window.winfo_rooty() + window.winfo_height())).save(artifact)
            app.tabs.select(2)
            window.geometry("940x820")
            window.update()
            time.sleep(0.2)
            for widget in app.settings_inputs:
                frame = app.save_button.master
                assert widget.winfo_rooty() + widget.winfo_height() < frame.winfo_rooty() + frame.winfo_height()
            ImageGrab.grab(bbox=(window.winfo_rootx(), window.winfo_rooty(),
                window.winfo_rootx() + window.winfo_width(), window.winfo_rooty() + window.winfo_height())).save(
                    root / ".artifacts/upscaler-desktop-settings.png")
            app.stop_button.invoke()
            pump(lambda: not app.controller.alive)
            pump(lambda: str(app.start_button.cget("state")) == "normal")
            app.start_button.invoke()
            pump(lambda: app.controller.state in {"running", "error"})
            assert app.controller.state == "running", app.controller.error
            assert not errors, errors
            print("PASS: Tk buttons, address copy, token masking, authenticated HTTP, stop and restart")
            print(f"Screenshot: {artifact}")
        finally:
            app.controller.stop()
            if app.controller.thread:
                app.controller.thread.join(10)
            app.monitor_stop.set()
            app.monitor.join(5)
            app._destroy()


if __name__ == "__main__":
    main()
