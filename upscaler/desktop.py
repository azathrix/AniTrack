"""Windows desktop control panel for the local GPU node."""
import ctypes
import logging
import os
import queue
import threading
import time
import tkinter as tk
from collections import deque
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from tkinter import filedialog, messagebox, ttk

from .controller import NodeController, machine_snapshot, task_snapshot
from .engine import readiness
from .runtime import InstanceLock, Settings, configure, local_addresses, project_root

TITLE = "Anitrick · 台式机超分"
BG, CARD, INK, MUTED, ACCENT = "#f3f5fa", "#ffffff", "#202738", "#707b90", "#6257e8"
STATES = {"queued": "等待处理", "running": "处理中", "completed": "已完成", "failed": "失败", "cancelled": "已取消"}


class LogBuffer(logging.Handler):
    def __init__(self, token):
        super().__init__()
        self.lines = deque(maxlen=500)
        self.token = token
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.lines.append(self.format(record).replace(self.token, "[令牌已隐藏]"))


class DesktopApp:
    def __init__(self, window, root):
        self.window, self.root = window, root
        self.controller = NodeController(root)
        self.closing = False
        self.monitor_stop = threading.Event()
        self.snapshots = queue.Queue(maxsize=1)
        self.tasks = {}
        self.last_logs = ""
        self.notice_until = 0
        config_error = ""
        try:
            self.settings = Settings.load(root)
        except (OSError, ValueError, TypeError) as exc:
            self.settings = Settings().validate(root)
            config_error = f"设置文件读取失败，已使用默认设置：{exc}"
        self.token = configure(root, self.settings)
        self.log_buffer = LogBuffer(self.token)
        self.log_file = RotatingFileHandler(root / "data/upscaler/desktop.log", maxBytes=2_000_000,
            backupCount=2, encoding="utf-8")
        self.log_file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        for name in ("uvicorn", "upscaler"):
            logger = logging.getLogger(name)
            logger.setLevel(logging.INFO)
            logger.addHandler(self.log_buffer)
            logger.addHandler(self.log_file)
        self.window.title(TITLE)
        self.window.geometry("1020x870")
        self.window.minsize(940, 820)
        self.window.configure(bg=BG)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._style()
        self._build()
        self.window.report_callback_exception = self._callback_error
        if config_error:
            logging.getLogger("upscaler.desktop").warning(config_error)
        logging.getLogger("upscaler.desktop").info("控制面板已打开，模型：%s", self.settings.model)
        self.monitor = threading.Thread(target=self._monitor, daemon=True, name="desktop-monitor")
        self.monitor.start()
        self.window.after(150, self._refresh)
        if self.settings.auto_start:
            self.window.after(400, self.start)

    def _style(self):
        style = ttk.Style(self.window)
        style.theme_use("clam")
        self.window.option_add("*Font", ("Microsoft YaHei UI", 10))
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("TLabel", background=BG, foreground=INK)
        style.configure("Card.TLabel", background=CARD, foreground=INK)
        style.configure("Muted.TLabel", background=CARD, foreground=MUTED)
        style.configure("TButton", padding=(14, 8), background="#e9ecf5", foreground=INK, borderwidth=0)
        style.map("TButton", background=[("active", "#dfe3f0")])
        style.configure("Accent.TButton", background=ACCENT, foreground="white")
        style.map("Accent.TButton", background=[("disabled", "#b5b1dd"), ("active", "#5046cd")],
            foreground=[("disabled", "#ffffff")])
        style.configure("TEntry", padding=7, fieldbackground=CARD)
        style.configure("TCombobox", padding=7)
        style.configure("TCheckbutton", background=CARD, foreground=INK)
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(22, 10), background="#e9ecf5")
        style.map("TNotebook.Tab", background=[("selected", CARD)], foreground=[("selected", ACCENT)])
        style.configure("Treeview", rowheight=34, background=CARD, fieldbackground=CARD,
            foreground=INK, borderwidth=0, bordercolor="#e9ecf5")
        style.configure("Treeview.Heading", background="#eef0f7", foreground=MUTED, padding=(8, 9))
        style.map("Treeview", background=[("selected", "#eceaff")], foreground=[("selected", INK)])
        style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#edeef6", borderwidth=0)

    def _build(self):
        header = tk.Frame(self.window, bg="#20263b", padx=28, pady=20)
        header.pack(fill="x")
        tk.Label(header, text="ANITRICK  /  GPU NODE", bg="#20263b", fg="#b5adff",
            font=("Segoe UI", 9, "bold")).pack(anchor="w")
        title_row = tk.Frame(header, bg="#20263b")
        title_row.pack(fill="x", pady=(5, 0))
        tk.Label(title_row, text="台式机超分", bg="#20263b", fg="white",
            font=("Microsoft YaHei UI", 22, "bold")).pack(side="left")
        self.status_label = tk.Label(title_row, text="●  服务已停止", bg="#20263b", fg="#c3cada",
            font=("Microsoft YaHei UI", 11))
        self.status_label.pack(side="right")
        tk.Label(header, text="NAS 负责派发任务，这台电脑负责提升画质。", bg="#20263b", fg="#b6bfd1").pack(anchor="w", pady=(5, 0))

        body = ttk.Frame(self.window, padding=(24, 16))
        body.pack(fill="both", expand=True)
        service = ttk.Frame(body, style="Card.TFrame", padding=18)
        service.pack(fill="x")
        service.columnconfigure(1, weight=1)
        ttk.Label(service, text="服务连接", style="Card.TLabel", font=("Microsoft YaHei UI", 12, "bold")).grid(row=0, column=0, sticky="w")
        actions = ttk.Frame(service, style="Card.TFrame")
        actions.grid(row=0, column=1, columnspan=3, sticky="e")
        self.start_button = ttk.Button(actions, text="启动服务", style="Accent.TButton", command=self.start)
        self.start_button.pack(side="left", padx=(0, 8))
        self.stop_button = ttk.Button(actions, text="停止服务", command=self.stop, state="disabled")
        self.stop_button.pack(side="left")
        self.address = tk.StringVar()
        ttk.Label(service, text="NAS 连接地址", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(16, 8), padx=(0, 14))
        self.address_picker = ttk.Combobox(service, textvariable=self.address, state="readonly")
        self.address_picker.grid(row=1, column=1, columnspan=2, sticky="ew", pady=(16, 8))
        ttk.Button(service, text="复制地址", command=lambda: self.copy(self.address.get(), "地址已复制")).grid(row=1, column=3, padx=(10, 0), pady=(16, 8))
        ttk.Label(service, text="节点令牌", style="Muted.TLabel").grid(row=2, column=0, sticky="w")
        self.token_var = tk.StringVar(value=self.token)
        self.token_entry = ttk.Entry(service, textvariable=self.token_var, show="●", state="readonly")
        self.token_entry.grid(row=2, column=1, sticky="ew")
        self.reveal_button = ttk.Button(service, text="显示", command=self.reveal)
        self.reveal_button.grid(row=2, column=2, padx=(10, 0))
        ttk.Button(service, text="复制令牌", command=lambda: self.copy(self.token, "令牌已复制，请粘贴到 NAS 的 AI 超分设置")).grid(row=2, column=3, padx=(10, 0))
        self.connection_hint = tk.StringVar(value="在 NAS 的「设置 → AI 超分」填写地址和令牌，再测试连接。")
        ttk.Label(service, textvariable=self.connection_hint, style="Muted.TLabel", wraplength=850).grid(row=3, column=0, columnspan=4, sticky="w", pady=(12, 0))

        metrics = ttk.Frame(body, style="Card.TFrame", padding=(18, 12))
        metrics.pack(fill="x", pady=(12, 12))
        self.engine_var = tk.StringVar(value="正在检查模型与 FFmpeg…")
        self.disk_var = tk.StringVar(value="正在读取磁盘空间…")
        self.gpu_var = tk.StringVar(value="正在读取显卡信息…")
        ttk.Label(metrics, textvariable=self.engine_var, style="Card.TLabel").pack(anchor="w")
        ttk.Label(metrics, textvariable=self.gpu_var, style="Muted.TLabel", wraplength=880).pack(anchor="w", pady=(6, 0))
        ttk.Label(metrics, textvariable=self.disk_var, style="Muted.TLabel").pack(anchor="w", pady=(6, 0))

        self.footer_var = tk.StringVar(value="就绪 · 最小化后继续运行，退出时停止服务")
        ttk.Label(body, textvariable=self.footer_var, foreground=MUTED, wraplength=920).pack(side="bottom", anchor="w", pady=(12, 0))
        tabs = ttk.Notebook(body, height=250)
        tabs.pack(fill="both", expand=True)
        self.tabs = tabs
        task_tab = ttk.Frame(tabs, style="Card.TFrame", padding=14)
        log_tab = ttk.Frame(tabs, style="Card.TFrame", padding=14)
        config_tab = ttk.Frame(tabs, style="Card.TFrame", padding=18)
        help_tab = ttk.Frame(tabs, style="Card.TFrame", padding=18)
        for frame, name in ((task_tab, "任务进度"), (log_tab, "服务日志"), (config_tab, "节点设置"), (help_tab, "连接说明")):
            tabs.add(frame, text=name)
        self.task_summary = tk.StringVar(value="暂无任务，等待 NAS 派发")
        ttk.Label(task_tab, textvariable=self.task_summary, style="Card.TLabel").pack(anchor="w", pady=(0, 8))
        self.progress = ttk.Progressbar(task_tab, maximum=100)
        self.progress.pack(fill="x", pady=(0, 12))
        footer = ttk.Frame(task_tab, style="Card.TFrame")
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Label(footer, text="完成并被 NAS 取回的任务会自动清理。", style="Muted.TLabel").pack(side="left")
        ttk.Button(footer, text="任务详情 / 引擎日志", command=self.task_details).pack(side="right")
        table = ttk.Frame(task_tab, style="Card.TFrame")
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("id", "state", "height", "progress", "message"), show="headings", height=4)
        for key, title, width in (("id", "任务编号", 130), ("state", "状态", 85), ("height", "目标", 70),
                ("progress", "进度", 65), ("message", "处理信息", 430)):
            self.tree.heading(key, text=title, anchor="w")
            self.tree.column(key, width=width, minwidth=60, stretch=key == "message")
        self.tree.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<Double-1>", lambda _: self.task_details())
        ttk.Button(log_tab, text="打开日志文件夹", command=lambda: self.open_folder(self.root / "data/upscaler")).pack(side="bottom", anchor="e", pady=(10, 0))
        self.log_text = self._text(log_tab)
        self._settings_ui(config_tab)
        help_text = (
            "1   点击「启动服务」，看到运行中后复制连接地址与令牌。\n\n"
            "2   在 NAS 的「设置 → AI 超分」填写这两项，点击「保存并测试连接」。\n\n"
            "3   在作品的 AI 超分页面选择作品、一季或几集，任务会自动传到这台电脑。\n\n"
            "最小化窗口后服务继续运行；退出窗口会停止服务。正在处理的任务会保留，\n"
            "下次启动时从头处理当前视频。任务取消和重试在 NAS 页面操作。\n\n"
            "如 NAS 连接失败：确认两台机器互通，并检查 Windows 防火墙是否允许\n"
            "NAS 访问所设端口（默认 TCP 8091）。多网卡时选择 NAS 可访问的地址。\n\n"
            "令牌沿用现有 node.token；不要公开令牌或将服务直接暴露到公网。"
        )
        help_area = self._text(help_tab)
        help_area.configure(state="normal")
        help_area.insert("1.0", help_text)
        help_area.configure(state="disabled")
        self._addresses()

    def _settings_ui(self, frame):
        frame.columnconfigure(1, weight=1)
        self.host_var = tk.StringVar(value=self.settings.host)
        self.port_var = tk.StringVar(value=str(self.settings.port))
        self.engine_path_var = tk.StringVar(value=self.settings.engine)
        self.gpu_id_var = tk.StringVar(value=self.settings.gpu)
        self.auto_var = tk.BooleanVar(value=self.settings.auto_start)
        self.settings_inputs = []
        ttk.Label(frame, text="监听地址 / 端口", style="Muted.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 16), pady=3)
        network = ttk.Frame(frame, style="Card.TFrame")
        network.grid(row=0, column=1, sticky="ew", pady=3)
        network.columnconfigure(0, weight=1)
        host = ttk.Entry(network, textvariable=self.host_var)
        host.grid(row=0, column=0, sticky="ew")
        ttk.Label(network, text="端口", style="Muted.TLabel").grid(row=0, column=1, padx=12)
        port = ttk.Entry(network, textvariable=self.port_var, width=8)
        port.grid(row=0, column=2)
        self.settings_inputs.extend((host, port))
        for row, (label, variable) in enumerate((("引擎文件", self.engine_path_var), ("Vulkan GPU 编号", self.gpu_id_var)), 1):
            ttk.Label(frame, text=label, style="Muted.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 16), pady=5)
            entry = ttk.Entry(frame, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", pady=5)
            self.settings_inputs.append(entry)
        browse = ttk.Button(frame, text="浏览…", command=self.browse)
        browse.grid(row=1, column=2, padx=(10, 0))
        self.settings_inputs.append(browse)
        auto = ttk.Checkbutton(frame, text="打开此程序时自动启动超分服务", variable=self.auto_var)
        auto.grid(row=3, column=1, sticky="w", pady=(8, 0))
        self.settings_inputs.append(auto)
        self.save_button = ttk.Button(frame, text="保存设置", command=self.save_settings)
        self.save_button.grid(row=4, column=2, pady=(8, 0))
        self.settings_inputs.append(self.save_button)
        ttk.Label(frame, text="0.0.0.0 允许局域网连接；127.0.0.1 仅限本机。GPU 留空自动选择。\n"
            "修改设置前请先停止服务。此选项不会添加 Windows 开机启动项。", style="Muted.TLabel").grid(
                row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

    @staticmethod
    def _text(parent):
        frame = ttk.Frame(parent, style="Card.TFrame")
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="word", bg="#f7f8fc", fg=INK, relief="flat", padx=12, pady=10,
            font=("Microsoft YaHei UI", 9), state="disabled", height=6)
        text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        return text

    def _addresses(self):
        hosts = local_addresses() if self.settings.host == "0.0.0.0" else [self.settings.host]
        values = [f"http://{host}:{self.settings.port}" for host in hosts or ["127.0.0.1"]]
        self.address_picker.configure(values=values)
        if self.address.get() not in values:
            self.address.set(values[0])
        if self.settings.host == "127.0.0.1" or not hosts:
            self.connection_hint.set("当前仅有本机地址，NAS 无法连接；请在节点设置中使用局域网监听地址。")
        else:
            self.connection_hint.set("在 NAS 的「设置 → AI 超分」填写地址和令牌，再测试连接。多网卡时可下拉选择地址。")

    def save_settings(self):
        if self.controller.alive:
            self.notice("请先停止服务，再修改设置")
            return False
        try:
            settings = replace(self.settings, host=self.host_var.get().strip(), port=self.port_var.get().strip(),
                engine=self.engine_path_var.get().strip(), gpu=self.gpu_id_var.get().strip(), auto_start=self.auto_var.get()).validate(self.root)
            settings.save(self.root)
            configure(self.root, settings)
            self.settings = settings
            self._addresses()
            self.notice("设置已保存")
            return True
        except (OSError, ValueError) as exc:
            messagebox.showerror("设置未保存", str(exc), parent=self.window)
            return False

    def start(self):
        if not self.controller.alive and self.save_settings():
            self.controller.start(self.settings)

    def stop(self):
        self.controller.stop()
        self.notice("正在停止服务并释放 GPU，未完成任务会保留")

    def close(self):
        if (self.controller.alive and not self.closing
                and not messagebox.askokcancel("退出超分节点", "退出会停止服务。正在处理的任务会保留，\n下次启动时从头处理当前视频。\n\n继续退出？（仅需后台运行时请最小化窗口）", parent=self.window)):
            return
        self.closing = True
        self.controller.stop()
        if not self.controller.alive:
            self._destroy()

    def _destroy(self):
        self.monitor_stop.set()
        for name in ("uvicorn", "upscaler"):
            logger = logging.getLogger(name)
            logger.removeHandler(self.log_buffer)
            logger.removeHandler(self.log_file)
        self.log_file.close()
        self.window.destroy()

    def notice(self, message):
        self.notice_until = time.monotonic() + 6
        self.footer_var.set(message)

    def copy(self, value, message):
        self.window.clipboard_clear()
        self.window.clipboard_append(value)
        self.notice(message)

    def reveal(self):
        visible = self.token_entry.cget("show") == ""
        self.token_entry.configure(show="●" if visible else "")
        self.reveal_button.configure(text="显示" if visible else "隐藏")

    def browse(self):
        path = filedialog.askopenfilename(parent=self.window, title="选择 Real-ESRGAN 引擎",
            filetypes=[("Windows 程序", "*.exe"), ("所有文件", "*")])
        if path:
            self.engine_path_var.set(path)

    def open_folder(self, path):
        try:
            os.startfile(str(path))
        except OSError as exc:
            self.notice(f"无法打开文件夹：{exc}")

    def task_details(self):
        selection = self.tree.selection()
        if not selection:
            self.notice("请先选择一个任务")
            return
        identity = selection[0]
        data = self.tasks.get(identity, {})
        dialog = tk.Toplevel(self.window)
        dialog.title("任务详情 · " + identity[:12])
        dialog.geometry("820x480")
        text = self._text(dialog)
        path = self.root / "data/upscaler/tasks" / identity / "engine.log"
        try:
            with path.open("rb") as source:
                source.seek(max(0, path.stat().st_size - 16000))
                log = source.read().decode("utf-8", errors="replace")
        except OSError:
            log = "暂无引擎日志，或任务已被 NAS 取回并清理。"
        content = f"任务：{identity}\n状态：{STATES.get(data.get('state'), '未知')}\n{data.get('error') or data.get('message', '')}\n\n最近的引擎日志：\n{log}"
        text.configure(state="normal")
        text.insert("1.0", content.replace(self.token, "[令牌已隐藏]"))
        text.configure(state="disabled")
        text.see("end")

    def _monitor(self):
        machine, count = {}, 0
        while not self.monitor_stop.is_set():
            try:
                if count % 5 == 0:
                    machine = machine_snapshot(self.root)
                snapshot = {"tasks": task_snapshot(self.root), "machine": machine, "engine": readiness()}
                if self.snapshots.full():
                    self.snapshots.get_nowait()
                self.snapshots.put_nowait(snapshot)
            except Exception:
                logging.getLogger("upscaler.desktop").exception("读取节点状态失败")
            count += 1
            self.monitor_stop.wait(1)

    def _refresh(self):
        if self.closing and not self.controller.alive:
            self._destroy()
            return
        state = self.controller.state
        labels = {"stopped": "服务已停止", "starting": "正在启动", "running": "运行中", "stopping": "正在停止", "error": "启动失败"}
        colors = {"running": "#88e2bb", "error": "#ffaaaa", "starting": "#e9d58d", "stopping": "#e9d58d"}
        self.status_label.configure(text="●  " + labels.get(state, state), fg=colors.get(state, "#c3cada"))
        busy = self.controller.alive or self.closing
        self.start_button.configure(state="disabled" if busy else "normal")
        self.stop_button.configure(state="normal" if self.controller.alive and state != "stopping" else "disabled")
        for widget in self.settings_inputs:
            widget.configure(state="disabled" if busy else "normal")
        if time.monotonic() >= self.notice_until:
            self.footer_var.set(self.controller.error or ("正在安全停止服务，请稍候…" if self.closing
                else "最小化后继续运行 · 退出时停止服务 · 任务每秒更新"))
        try:
            snapshot = self.snapshots.get_nowait()
        except queue.Empty:
            snapshot = None
        if snapshot:
            ready = snapshot["engine"]
            self.engine_var.set("●  模型与 FFmpeg 已就绪  ·  Real-ESRGAN / 动画模型" if ready["ready"] else "●  " + ready["error"])
            machine = snapshot["machine"]
            self.disk_var.set(f"缓存磁盘可用 {machine.get('free_gb', 0):.1f} GB  ·  同时处理 1 个 GPU 任务")
            gpu = machine.get("gpu", "")
            self.gpu_var.set(gpu)
            self._tasks(snapshot["tasks"])
        self.log_buffer.acquire()
        try:
            logs = "\n".join(self.log_buffer.lines)
        finally:
            self.log_buffer.release()
        if logs != self.last_logs:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.insert("1.0", logs)
            self.log_text.configure(state="disabled")
            self.log_text.see("end")
            self.last_logs = logs
        self.window.after(250, self._refresh)

    def _tasks(self, tasks):
        self.tasks = {task["id"]: task for task in tasks}
        for identity in self.tree.get_children():
            if identity not in self.tasks:
                self.tree.delete(identity)
        for index, task in enumerate(tasks):
            identity = task["id"]
            progress = min(100, max(0, float(task.get("progress", 0)) * 100))
            state = task.get("state", "")
            message = task.get("error") or task.get("message") or ("等待 NAS 取回" if state == "completed" else "")
            values = (identity[:12], STATES.get(state, state), f"{task.get('height', '?')}p", f"{progress:.0f}%", message)
            if self.tree.exists(identity):
                self.tree.item(identity, values=values)
                self.tree.move(identity, "", index)
            else:
                self.tree.insert("", index, iid=identity, values=values)
        running = next((task for task in tasks if task.get("state") == "running"), None)
        queued = sum(task.get("state") == "queued" for task in tasks)
        self.progress["value"] = float(running.get("progress", 0)) * 100 if running else 0
        self.task_summary.set(f"正在处理 {running['id'][:12]}  ·  排队 {queued} 个" if running else
            f"当前 {len(tasks)} 个任务  ·  排队 {queued} 个" if tasks else "暂无任务，等待 NAS 派发")

    def _callback_error(self, kind, value, traceback):
        logging.getLogger("upscaler.desktop").error("窗口操作失败", exc_info=(kind, value, traceback))
        messagebox.showerror("操作未完成", str(value), parent=self.window)


def main():
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = project_root()
    lock = InstanceLock(root / "data/upscaler/desktop.lock")
    window = tk.Tk()
    window.withdraw()
    try:
        try:
            lock.acquire()
        except RuntimeError:
            if os.name == "nt":
                handle = ctypes.windll.user32.FindWindowW(None, TITLE)
                if handle:
                    ctypes.windll.user32.ShowWindow(handle, 9)
                    ctypes.windll.user32.SetForegroundWindow(handle)
                    return
            messagebox.showinfo(TITLE, "控制面板已经打开，请查看任务栏。", parent=window)
            return
        DesktopApp(window, root)
        window.deiconify()
        window.mainloop()
    except Exception as exc:  # noqa: BLE001 - surface startup failures in the desktop error dialog
        messagebox.showerror(TITLE, f"无法打开控制面板：{exc}", parent=window)
    finally:
        lock.release()


if __name__ == "__main__":
    main()
