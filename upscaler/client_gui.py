"""Small native Windows UI. Network work stays off Tk's event thread."""
import argparse
import ctypes
import json
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

import httpx

from .client import (
    ACTIVE,
    LABELS,
    ClientError,
    ClientQueue,
    NodeAPI,
    normalize_url,
    protect_token,
)
from .runtime import InstanceLock


def local_connection(root):
    """Read existing local connection details without starting/changing a service."""
    node = Path(root) / "data/upscaler"
    try:
        settings_path = node / "desktop.json"
        settings = json.loads(settings_path.read_text("utf-8")) if settings_path.exists() else {}
        host = settings.get("host", "0.0.0.0")
        if host in {"0.0.0.0", "::", ""}:
            host = "127.0.0.1"
        elif ":" in host:
            host = f"[{host}]"
        return f"http://{host}:{settings.get('port', 8091)}", (node / "node.token").read_text("utf-8").strip()
    except (OSError, ValueError):
        return "http://127.0.0.1:8091", ""


class ClientApp:
    def __init__(self, window, folder, root, auto_connect=True):
        self.window = window
        self.manager = ClientQueue(folder)
        self.events = queue.Queue()
        self.closed = False
        self.testing = False
        self.files = []
        self.last_rows = {}
        self.last_detail = None
        settings = self.manager.snapshot()["settings"]
        url, token = local_connection(root)
        if settings.get("url"):
            url = settings["url"]
            try:
                token = protect_token(settings.get("token", ""), decrypt=True)
            except (ClientError, ValueError):
                token = ""
        self.url = tk.StringVar(value=url)
        self.token = tk.StringVar(value=token)
        self.output = tk.StringVar(value=settings.get("output") or str(Path.home() / "Videos/Anitrick"))
        self.height = tk.StringVar(value=str(settings.get("height", 1080)) + "p")
        self.connection = tk.StringVar(value="尚未连接")
        self.selection = tk.StringVar(value="未选择视频")
        self.summary = tk.StringVar(value="0 个任务")
        self._build()
        self.manager.start()
        self.window.after(150, self._tick)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        if auto_connect and token:
            self.window.after(300, self.test_connection)

    def _build(self):
        w = self.window
        w.title("Anitrick 超分客户端")
        w.geometry("1080x750")
        w.minsize(900, 660)
        w.configure(background="#f3f5f8")
        font.nametofont("TkDefaultFont").configure(family="Microsoft YaHei UI", size=10)
        font.nametofont("TkTextFont").configure(family="Microsoft YaHei UI", size=10)
        style = ttk.Style(w)
        style.theme_use("clam")
        style.configure("TFrame", background="#f3f5f8")
        style.configure("Card.TFrame", background="white")
        style.configure("TLabel", background="white", foreground="#182437", font=("Microsoft YaHei UI", 10))
        style.configure("Muted.TLabel", foreground="#687789")
        style.configure("Heading.TLabel", font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("Title.TLabel", background="#f3f5f8", font=("Microsoft YaHei UI", 20, "bold"))
        style.configure("TButton", padding=(12, 7), font=("Microsoft YaHei UI", 10), background="#f0f3f7")
        style.map("TButton", background=[("active", "#e3e9f2")])
        style.configure("Primary.TButton", background="#285ddd", foreground="white", borderwidth=0)
        style.map("Primary.TButton", background=[("active", "#194cbd"), ("disabled", "#9aaccc")])
        style.configure("TEntry", padding=7, fieldbackground="#fcfdff")
        style.configure("TCombobox", padding=6)
        style.configure("Treeview", rowheight=34, font=("Microsoft YaHei UI", 10), borderwidth=0,
            background="white", fieldbackground="white")
        style.configure("Treeview.Heading", padding=(10, 9), background="#f3f6fa", font=("Microsoft YaHei UI", 10))
        style.map("Treeview", background=[("selected", "#e7efff")], foreground=[("selected", "#123f8c")])

        outer = ttk.Frame(w, padding=24)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)
        ttk.Label(outer, text="超分客户端", style="Title.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 18))

        connection = ttk.Frame(outer, style="Card.TFrame", padding=18)
        connection.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        connection.columnconfigure(1, weight=1)
        ttk.Label(connection, text="服务地址").grid(row=0, column=0, padx=(0, 14), sticky="w")
        self.url_entry = ttk.Entry(connection, textvariable=self.url)
        self.url_entry.grid(row=0, column=1, sticky="ew", padx=(0, 12))
        self.connect_button = ttk.Button(connection, text="测试连接", command=self.test_connection)
        self.connect_button.grid(row=0, column=2, sticky="ew")
        ttk.Label(connection, text="节点令牌").grid(row=1, column=0, padx=(0, 14), pady=(10, 0), sticky="w")
        self.token_entry = ttk.Entry(connection, textvariable=self.token, show="●")
        self.token_entry.grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=(10, 0))
        self.reveal_button = ttk.Button(connection, text="显示令牌", command=self.reveal)
        self.reveal_button.grid(row=1, column=2, sticky="ew", pady=(10, 0))
        ttk.Label(connection, textvariable=self.connection, style="Muted.TLabel", wraplength=850).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(12, 0))

        inputs = ttk.Frame(outer, style="Card.TFrame", padding=18)
        inputs.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        inputs.columnconfigure(1, weight=1)
        ttk.Label(inputs, text="本地视频").grid(row=0, column=0, padx=(0, 14), sticky="w")
        ttk.Label(inputs, textvariable=self.selection, style="Muted.TLabel").grid(row=0, column=1, sticky="w")
        self.choose_button = ttk.Button(inputs, text="选择视频…", command=self.choose_files)
        self.choose_button.grid(row=0, column=2, sticky="ew")
        ttk.Label(inputs, text="保存目录").grid(row=1, column=0, padx=(0, 14), pady=10, sticky="w")
        ttk.Entry(inputs, textvariable=self.output).grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=10)
        ttk.Button(inputs, text="浏览…", command=self.choose_output).grid(row=1, column=2, sticky="ew", pady=10)
        ttk.Label(inputs, text="目标画质").grid(row=2, column=0, padx=(0, 14), sticky="w")
        choices = ttk.Frame(inputs, style="Card.TFrame")
        choices.grid(row=2, column=1, sticky="w")
        ttk.Combobox(choices, textvariable=self.height, state="readonly", width=10,
            values=("720p", "1080p", "1440p", "2160p")).pack(side="left")
        ttk.Label(choices, text="另存新文件，保留原片", style="Muted.TLabel").pack(side="left", padx=15)
        self.start_button = ttk.Button(inputs, text="开始处理", style="Primary.TButton", command=self.submit)
        self.start_button.grid(row=2, column=2, sticky="ew")

        tasks = ttk.Frame(outer, style="Card.TFrame", padding=18)
        tasks.grid(row=3, column=0, sticky="nsew")
        tasks.columnconfigure(0, weight=1)
        tasks.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(tasks, style="Card.TFrame")
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        ttk.Label(toolbar, text="任务", style="Heading.TLabel").pack(side="left")
        ttk.Label(toolbar, textvariable=self.summary, style="Muted.TLabel").pack(side="left", padx=12)
        ttk.Button(toolbar, text="清理已完成", command=self.manager.clear_finished).pack(side="right")
        ttk.Button(toolbar, text="打开目录", command=self.open_output).pack(side="right", padx=(0, 8))
        ttk.Button(toolbar, text="重试", command=self.retry).pack(side="right", padx=(0, 8))
        ttk.Button(toolbar, text="取消", command=self.cancel).pack(side="right", padx=(0, 8))
        self.tree = ttk.Treeview(tasks, columns=("name", "height", "state", "progress"), show="headings", height=4)
        for name, label, width in (("name", "文件", 430), ("height", "目标", 85), ("state", "状态", 115), ("progress", "当前阶段进度", 130)):
            self.tree.heading(name, text=label, anchor="w")
            self.tree.column(name, width=width, minwidth=70, stretch=name == "name", anchor="w")
        self.tree.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(tasks, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind("<<TreeviewSelect>>", lambda event: self._detail())
        self.tree.bind("<Double-1>", lambda event: self.open_output())
        self.detail = tk.Text(tasks, height=3, wrap="word", relief="flat", background="#f7f9fc",
            foreground="#526276", padx=10, pady=8, font=("Microsoft YaHei UI", 9))
        self.detail.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.detail.insert("1.0", "支持 MP4、MKV。模型沿用服务端设置。")
        self.detail.configure(state="disabled")
        footer = ttk.Label(outer, text="关闭客户端后，服务端已接收的任务会继续；再次打开可取回结果。", style="Muted.TLabel")
        footer.configure(background="#f3f5f8")
        footer.grid(row=4, column=0, sticky="w", pady=(12, 0))

    def reveal(self):
        visible = bool(self.token_entry.cget("show"))
        self.token_entry.configure(show="" if visible else "●")
        self.reveal_button.configure(text="隐藏令牌" if visible else "显示令牌")

    def choose_files(self):
        selected = filedialog.askopenfilenames(parent=self.window, title="选择本地视频",
            filetypes=(("视频文件", "*.mp4 *.mkv"),))
        if selected:
            self.files = list(selected)
            self.selection.set(Path(selected[0]).name if len(selected) == 1 else f"已选择 {len(selected)} 个视频")

    def choose_output(self):
        selected = filedialog.askdirectory(parent=self.window, title="选择结果保存目录")
        if selected:
            self.output.set(selected)

    def _settings(self):
        url = normalize_url(self.url.get())
        token = self.token.get().strip()
        with NodeAPI(url, token):
            pass
        self.manager.settings(url=url, token=protect_token(token), output=self.output.get().strip(),
            height=int(self.height.get().rstrip("p")))
        return url, token

    def test_connection(self):
        if self.testing:
            return
        try:
            url, token = self._settings()
        except (ClientError, ValueError, OSError) as exc:
            self.connection.set(str(exc))
            return
        self.testing = True
        self.connect_button.configure(state="disabled")
        self.connection.set("正在连接…")

        def test():
            try:
                with NodeAPI(url, token) as api:
                    data = api.health()
                message = "已连接 · " + (data.get("engine") or data.get("model") or "超分节点")
            except httpx.TransportError:
                message = "连接失败：请先启动服务，并检查节点地址、端口和网络"
            except (ClientError, OSError, ValueError) as exc:
                message = str(exc)
            self.events.put(message)
        threading.Thread(target=test, daemon=True).start()

    def submit(self):
        try:
            if not self.files:
                raise ClientError("请先选择视频")
            if not self.output.get().strip():
                raise ClientError("请选择结果保存目录")
            url, token = self._settings()
            identities = self.manager.add(self.files, self.output.get().strip(), int(self.height.get().rstrip("p")), url, token)
            self.files = []
            self.selection.set("未选择视频")
            self._render()
            self.tree.selection_set(identities[0])
            self.tree.see(identities[0])
        except (ClientError, ValueError, OSError) as exc:
            messagebox.showerror("无法提交", str(exc), parent=self.window)

    def retry(self):
        try:
            url, token = self._settings()
            self.manager.retry(set(self.tree.selection()), url, token)
        except (ClientError, ValueError, OSError) as exc:
            messagebox.showerror("无法重试", str(exc), parent=self.window)

    def cancel(self):
        self.manager.cancel(set(self.tree.selection()))

    def open_output(self):
        selected = set(self.tree.selection())
        jobs = self.manager.snapshot()["jobs"]
        job = next((j for j in jobs if j["id"] in selected), None)
        folder = Path(job["destination"]).parent if job else Path(self.output.get()).expanduser()
        try:
            if not folder.is_dir():
                raise ClientError("保存目录尚未创建")
            os.startfile(str(folder))
        except (OSError, ClientError) as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self.window)

    def _render(self):
        jobs = self.manager.snapshot()["jobs"]
        rows = {j["id"]: (Path(j["source"]).name, f"{j['height']}p", LABELS.get(j["state"], j["state"]),
            f"{max(0, min(100, round(j.get('progress', 0) * 100)))}%") for j in jobs}
        for identity in self.last_rows.keys() - rows.keys():
            self.tree.delete(identity)
        for identity, values in rows.items():
            if identity not in self.last_rows:
                self.tree.insert("", "end", iid=identity, values=values)
            elif values != self.last_rows[identity]:
                self.tree.item(identity, values=values)
        self.last_rows = rows
        active = sum(j["state"] in ACTIVE for j in jobs)
        self.summary.set(f"{len(jobs)} 个任务" + (f" · {active} 个处理中" if active else ""))
        self._detail(jobs)

    def _detail(self, jobs=None):
        jobs = self.manager.snapshot()["jobs"] if jobs is None else jobs
        selected = set(self.tree.selection())
        job = next((j for j in jobs if j["id"] in selected), None)
        text = (f"{job['message']}\n保存到：{job['destination']}\n服务：{job['url']}" if job
            else "支持 MP4、MKV。模型沿用服务端设置。")
        if text != self.last_detail:
            self.detail.configure(state="normal")
            self.detail.delete("1.0", "end")
            self.detail.insert("1.0", text)
            self.detail.configure(state="disabled")
            self.last_detail = text

    def _tick(self):
        if self.closed:
            return
        while not self.events.empty():
            self.connection.set(self.events.get_nowait())
            self.testing = False
            self.connect_button.configure(state="normal")
        self._render()
        self.window.after(250, self._tick)

    def close(self):
        self.closed = True
        self.manager.close()
        # The process keeps its file lock until the network worker has stopped.
        self.window.withdraw()
        self._finish_close()

    def _finish_close(self):
        if self.manager.thread and self.manager.thread.is_alive():
            self.window.after(100, self._finish_close)
        else:
            self.window.destroy()


def main():
    parser = argparse.ArgumentParser(description="Anitrick Windows 超分客户端")
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    folder = args.data_dir or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Anitrick/UpscalerClient"
    window = tk.Tk()
    window.withdraw()
    instance = InstanceLock(folder / "client.lock")
    try:
        try:
            instance.acquire()
        except RuntimeError:
            messagebox.showinfo("超分客户端", "客户端已经打开，请在任务栏切换到已有窗口。", parent=window)
            return
        ClientApp(window, folder, root)
        window.deiconify()
        window.mainloop()
    except Exception as exc:  # noqa: BLE001 - a windowed executable has no console for startup failures
        messagebox.showerror("超分客户端", str(exc), parent=window)
    finally:
        instance.release()


if __name__ == "__main__":
    main()
