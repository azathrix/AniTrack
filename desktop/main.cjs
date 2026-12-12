const {
  app,
  BrowserWindow,
  dialog,
  ipcMain,
  Menu,
  Tray,
  net,
  shell,
  session,
} = require("electron");
const { spawn } = require("node:child_process");
const { randomBytes } = require("node:crypto");
const { createInterface } = require("node:readline");
const path = require("node:path");
const fs = require("node:fs");
const { download } = require("./updates.cjs");

const token = randomBytes(32).toString("hex");
const grant = randomBytes(32).toString("hex");
let child,
  win,
  tray,
  origin,
  quitting = false,
  updating = false;
const root = process.resourcesPath;
const icon = path.join(root, "anitrack.ico");
const smoke = process.env.ANITRACK_SMOKE_DIR;
if (smoke) app.setPath("userData", path.resolve(smoke));
app.setAppUserModelId("io.github.azathrix.anitrack");
const config = path.join(app.getPath("userData"), "config");
function show() {
  if (!win || win.isDestroyed()) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}
function fatal(message) {
  if (quitting) return;
  if (!smoke) dialog.showErrorBox("AniTrack 启动失败", message);
  else fs.writeFileSync(path.join(smoke, "failure.txt"), message);
  app.quit();
}

function startService() {
  fs.mkdirSync(config, { recursive: true });
  const log = fs.openSync(path.join(config, "service.log"), "w");
  child = spawn(path.join(root, "service", "AniTrackService.exe"), [], {
    windowsHide: true,
    cwd: config,
    stdio: ["pipe", "pipe", log],
    env: { ...process.env, PYTHONUTF8: "1" },
  });
  fs.closeSync(log);
  child.stdin.on("error", () => {});
  child.stdin.write(
    JSON.stringify({
      token,
      grant,
      config,
      web: path.join(root, "web"),
      downloads: path.join(smoke || app.getPath("videos"), "AniTrack"),
    }) + "\n",
  );
  child.once("exit", () => {
    child = null;
    if (quitting) app.exit();
    else fatal("本地服务意外退出，请检查 " + path.join(config, "service.log"));
  });
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(Error("本地服务启动超时")), 90000);
    child.once("error", reject);
    createInterface({ input: child.stdout }).on("line", (line) => {
      if (!/^\{"port":\s*\d+\}$/.test(line)) return;
      clearTimeout(timeout);
      resolve("http://127.0.0.1:" + JSON.parse(line).port);
    });
  });
}
function handle(name, action) {
  ipcMain.handle(name, (event, ...args) => {
    if (
      event.sender !== win.webContents ||
      event.senderFrame !== win.webContents.mainFrame ||
      new URL(event.senderFrame.url).origin !== origin
    )
      throw Error("无效窗口");
    return action(...args);
  });
}
async function start() {
  origin = await startService();
  Menu.setApplicationMenu(null);
  const ses = session.defaultSession;
  ses.setPermissionRequestHandler((_, __, callback) => callback(false));
  ses.webRequest.onBeforeSendHeaders(
    { urls: ["http://127.0.0.1/*"] },
    (details, callback) => {
      if (
        new URL(details.url).origin === origin &&
        details.webContentsId === win?.webContents.id
      )
        details.requestHeaders["X-AniTrack-Desktop"] = token;
      callback({ requestHeaders: details.requestHeaders });
    },
  );
  win = new BrowserWindow({
    width: 1280,
    height: 830,
    minWidth: 880,
    minHeight: 600,
    show: false,
    icon,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//.test(url) && new URL(url).origin !== origin)
      void shell.openExternal(url);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (event, url) => {
    if (new URL(url).origin !== origin) event.preventDefault();
  });
  win.on("close", (event) => {
    if (!quitting) {
      event.preventDefault();
      win.hide();
    }
  });
  if (!smoke) {
    tray = new Tray(icon);
    tray.setToolTip("AniTrack");
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: "打开 AniTrack", click: show },
        { label: "退出", click: () => app.quit() },
      ]),
    );
    tray.on("click", show);
    win.once("ready-to-show", () => {
      if (!process.argv.includes("--tray")) show();
    });
  }
  handle("pick-folder", async () => {
    const result = await dialog.showOpenDialog(win, {
      properties: ["openDirectory", "createDirectory"],
    });
    if (result.canceled) return null;
    const response = await fetch(origin + "/desktop/grant", {
      method: "POST",
      body: JSON.stringify({ path: result.filePaths[0] }),
      headers: { "X-AniTrack-Desktop": token, "X-AniTrack-Grant": grant },
    });
    if (!response.ok) throw Error("请选择具体的媒体文件夹，路径不能包含分号");
    return (await response.json()).path;
  });
  handle("startup", (enabled) => {
    const options = { args: ["--tray"] };
    if (typeof enabled === "boolean")
      app.setLoginItemSettings({ ...options, openAtLogin: enabled });
    return app.getLoginItemSettings(options).openAtLogin;
  });
  handle("open-config", () => shell.openPath(config));
  handle("releases", () =>
    shell.openExternal("https://github.com/azathrix/AniTrack/releases/latest"),
  );
  handle("download-update", async () => {
    if (updating) throw Error("更新正在下载");
    updating = true;
    try {
      const installed = fs.existsSync(
        path.join(path.dirname(process.execPath), "Uninstall AniTrack.exe"),
      );
      const file = await download(
        net,
        app.getVersion(),
        installed,
        app.getPath("downloads"),
      );
      const choice = await dialog.showMessageBox(win, {
        type: "info",
        message: "新版已通过 SHA-256 校验",
        detail: installed
          ? "退出后运行安装程序，启动新版后可继续下载。"
          : "请退出后解压到新目录，原有配置将保留。",
        buttons: installed ? ["退出并安装", "打开所在目录"] : ["打开所在目录"],
      });
      if (installed && choice.response === 0) {
        const error = await shell.openPath(file);
        if (error) throw Error(error);
        app.quit();
      } else shell.showItemInFolder(file);
    } finally {
      updating = false;
    }
  });
  await win.loadURL(origin + "/");
  if (smoke) {
    const result = await win.webContents.executeJavaScript(`(async()=>{
      const auth=await (await fetch('/api/v1/auth/status')).json();
      const settings=await (await fetch('/api/v1/settings')).json();
      for(let i=0;i<100&&!document.querySelector('.sidebar');i++)await new Promise(r=>setTimeout(r,100));
      return {auth,bridge:!!window.aniTrack,home:!!document.querySelector('.sidebar'),
        login:!!document.querySelector('[aria-label="退出登录"]'),storage:!!settings.storage.download_path};
    })()`);
    result.denied = (await fetch(origin + "/api/v1/settings")).status;
    const headers = { "X-AniTrack-Desktop": token };
    result.account = (
      await fetch(origin + "/api/v1/auth/setup", { method: "POST", headers })
    ).status;
    result.crossSite = (
      await fetch(origin + "/api/v1/settings", {
        headers: { ...headers, Origin: "https://example.org" },
      })
    ).status;
    const folder = path.join(smoke, "媒体库");
    fs.mkdirSync(folder, { recursive: true });
    const request = { method: "POST", body: JSON.stringify({ path: folder }) };
    result.blocked = (
      await fetch(origin + "/desktop/grant", { ...request, headers })
    ).status;
    result.granted = (
      await fetch(origin + "/desktop/grant", {
        ...request,
        headers: { ...headers, "X-AniTrack-Grant": grant },
      })
    ).status;
    result.folder = (
      await (await fetch(origin + "/api/v1/settings", { headers })).json()
    ).roots.includes(folder);
    fs.writeFileSync(path.join(smoke, "smoke.json"), JSON.stringify(result));
    app.quit();
  }
}
if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on("second-instance", show);
  app.on("before-quit", (event) => {
    if (!child) return;
    event.preventDefault();
    if (quitting) return;
    quitting = true;
    child.stdin.end("\n");
    setTimeout(() => {
      child?.kill();
      app.exit();
    }, 20000).unref();
  });
  app
    .whenReady()
    .then(start)
    .catch((error) => fatal(error.message));
}
