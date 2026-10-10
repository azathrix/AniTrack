"""Visible-console launcher: Ctrl+C gracefully stops the Web UI and GPU worker."""
import argparse
import logging
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))


def main():
    import uvicorn

    from upscaler.runtime import InstanceLock
    from upscaler.web import create_app
    from upscaler.windows_job import own_child_processes

    parser = argparse.ArgumentParser(description="Anitrick 超分服务与本地 Web 控制面板")
    parser.add_argument("--port", type=int, default=8092, help="本地控制面板端口")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-auto-start", action="store_true")
    parser.add_argument("--root", type=Path, default=root, help="独立配置与任务目录所在项目根目录")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须为 1～65535")
    args.root = args.root.resolve()
    url = f"http://127.0.0.1:{args.port}"
    with InstanceLock(args.root / "data/upscaler/web.lock"):
        own_child_processes()
        handler = RotatingFileHandler(args.root / "data/upscaler/web.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
            handlers=[logging.StreamHandler(sys.stdout), handler])
        app = create_app(args.root, args.port, not args.no_auto_start)
        print(f"\nAnitrick 超分节点\n控制面板：{url}\n保持本控制台打开。按 Ctrl+C 停止全部服务。\n", flush=True)
        if not args.no_browser:
            def open_when_ready():
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                for _ in range(30):
                    try:
                        with opener.open(url, timeout=0.5):
                            webbrowser.open(url)
                            return
                    except OSError:
                        time.sleep(0.2)
            threading.Thread(target=open_when_ready, daemon=True).start()
        try:
            uvicorn.run(app, host="127.0.0.1", port=args.port, log_config=None, access_log=False)
        finally:
            handler.close()


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        sys.exit(1)
