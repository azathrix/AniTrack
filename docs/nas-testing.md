# NAS 测试部署

## Windows 上传

先在资源管理器中打开 `\\InputName\docker` 并登录，然后双击 `scripts/upload-nas.bat`。窗口会保留上传结果；它仅为本次 PowerShell 进程使用 `Bypass`，不会修改系统执行策略。

也可以在项目目录运行：

```powershell
.\scripts\upload-nas.bat
```

默认上传到 `\\InputName\docker\anitrack`。脚本使用 Git 文件清单读取当前工作区，未提交的源码修改也会上传；不会上传 `.git`、本地媒体、数据库、令牌、依赖和构建产物，也不会覆盖 NAS 的 `.env.nas` 或删除 NAS 文件。每个变更文件复制后校验 SHA-256；内容没变的文件跳过。

预览或指定其他共享目录：

```powershell
.\scripts\upload-nas.bat -WhatIf
.\scripts\upload-nas.bat -Destination "\\NAS地址\docker\anitrack"
```

## NAS 部署

安装并启动群晖 Container Manager / Docker，通过 SSH 登录 NAS 后运行：

```sh
cd /volume1/docker/anitrack
sudo sh scripts/deploy-nas.sh
```

| 项目 | NAS 默认值 | 容器内 |
| --- | --- | --- |
| 上传源码 | `/volume1/docker/anitrack` | 构建使用 |
| 网页端口 | `9527` | `8080` |
| 媒体目录 | `/volume1/Assets3/Media` | `/media` |
| 配置与数据库 | `/volume1/docker/anitrick/data` | `/config` |

源码目录是 **anitrack**，数据目录是 **anitrick/data**，按照本次指定的路径设置。它们是独立目录。脚本必须在 NAS 本机执行，数据库通过本机目录挂载，不在 Windows SMB 共享上运行。

脚本会构建镜像、检查容器内目录读写与 FFmpeg/ffprobe、启动服务并等待健康检查通过。默认启用浏览器解析容器，供 Kazumi 脚本页面使用；共享随机密钥自动生成并保存在 `.env.nas`，不会输出到终端。首次构建需要访问镜像仓库、npm、PyPI 及 Chromium 下载源。

看到 `AniTrack is ready` 后访问 **`http://NAS地址:9527`**。NAS 首次部署需要创建账号并配置媒体库；Windows 预览环境的数据库和媒体不会随源码上传。

## 修改路径和权限

```sh
sudo sh scripts/deploy-nas.sh \
  --media /volume1/Assets3/Media \
  --data /volume1/docker/anitrick/data \
  --port 9527
```

默认运行身份使用执行 `sudo` 前的 NAS 用户 UID/GID。使用 `id 用户名` 查看需要访问媒体的用户身份；也可明确指定：

```sh
sudo sh scripts/deploy-nas.sh --uid 1026 --gid 100
```

脚本只为新建的数据目录设置属主，不递归修改现有目录权限。读写检查失败时，通过群晖权限设置允许该 UID/GID 访问媒体、下载与配置目录，再重跑脚本。媒体目录必须已存在；配置目录可以由脚本新建。修改数据路径会使用那个路径中的数据库，不会自动搬迁旧数据。

低内存设备可加 `--without-browser`，以后用 `--with-browser` 重新启用。禁用时，依赖网页脚本的来源将无法解析。

## 媒体和 qBittorrent

在 AniTrack 中填写 `/media` 下的实际目录。例如 NAS 上的 `/volume1/Assets3/Media/Download` 对应 `/media/Download`，下载和归档均在同一个挂载中。

若 qBittorrent 也将该共享根目录挂载为 `/media`，两端保存路径可以直接对应。若 qBittorrent 用 `/downloads`，在 AniTrack 下载器设置里添加 `/downloads` → `/media/Download` 的映射。目录名和大小写以实际挂载为准。qBittorrent 地址填写 NAS 局域网 IP 和它的端口，不能填写 `127.0.0.1`。

## 后续更新和日志

重新运行 Windows 上传脚本，然后在 NAS 重跑 `sudo sh scripts/deploy-nas.sh`。不传参数时沿用 `.env.nas` 的路径、端口、UID/GID 和解析密钥。构建或目录检查失败不会替换正在运行的服务。

### 构建误加载旧前端文件

如果日志出现 `failed to load config from /build/vite.config.js` 和缺少 `@vitejs/plugin-vue`，检查部署目录是否残留旧的 `frontend/vite.config.js`。本项目使用 React，正式配置为 `frontend/vite.config.ts`；Vite 自动发现配置时会优先选择 `.js`。

如果出现 `Rollup failed to resolve import "axios" from "/build/src/api.js"`，则是源码目录中的旧 JavaScript 文件覆盖了当前的 `src/api.ts`。当前 API 使用原生 `fetch`，无需安装 `axios`。

重新上传最新源码（包含根目录 `.dockerignore`）后重跑部署脚本即可。构建和开发命令显式指定 `.ts` 配置，源码解析优先使用 TypeScript；Docker 只复制受维护的配置入口，并排除 `frontend/src` 中残留的 `.js`、`.jsx`、`.mjs` 文件。无需安装 Vue 插件或清理数据库、媒体及 Docker 缓存。

### 构建耗时与缓存

首次构建需要下载 FFmpeg 系统依赖和 Chromium，耗时受 NAS 网络、CPU 和磁盘影响。只要日志仍在下载、解包，就先让当前构建完成；不必为更新构建文件中断它。

后续构建会复用已完成的镜像层。后端依赖已与源码安装分开，修改业务代码不再重装所有 Python 依赖，并使用 BuildKit 缓存 pip 下载。前端依赖原本已独立缓存。不要在正常更新前执行 `docker builder prune`、`docker system prune` 或使用 `--no-cache`，否则会丢失可复用的构建缓存。

解析容器将 Python 依赖、浏览器系统依赖和浏览器下载分成独立步骤。浏览器下载失败后重跑，可以复用前面成功的步骤；只安装当前解析方式使用的 Chromium headless shell，省去完整桌面版 Chromium 下载。参见 [Docker 构建缓存](https://docs.docker.com/build/cache/optimize/) 和 [Playwright headless shell](https://playwright.dev/python/docs/browsers#chromium-headless-shell)。

从旧 Dockerfile 切换到本次优化版本时，Python 依赖和解析容器的新步骤仍需首次构建；主服务 FFmpeg 安装步骤未改，已有缓存仍可复用。缓存需要保留在同一台 NAS、同一个 Docker 构建器中，且依赖、基础镜像和相关构建参数未改变。

如果希望首次部署也省去编译安装，后续可采用预构建镜像，由其他机器或 CI 构建后供 NAS 拉取或导入。当前部署脚本仍在 NAS 本机构建，尚未配置镜像发布仓库。

```sh
docker compose --env-file .env.nas -p anitrack ps
docker compose --env-file .env.nas -p anitrack logs --tail=100 anitrick
docker compose --env-file .env.nas -p anitrack stop
```

`anitrick` 是保留兼容的 Compose 服务名，主容器名为 `anitrack`。旧版独立 Compose 可将以上 `docker compose` 换成 `docker-compose`。

上传不会删除旧源码；将来若某次升级涉及删除或移动模块，应先将旧源码目录改名保留，再上传完整源码，并复制原 `.env.nas`。配置与媒体位于独立目录，继续使用原路径即可。
