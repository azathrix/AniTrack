# AniTrack

<img src="frontend/public/anitrack-logo.png" alt="AniTrack" width="240">

AniTrack 支持独立的 Windows 客户端和 Docker 服务器。Windows 版免登录，下载后即可使用。服务器版适合 NAS 常驻运行，保留管理员认证，支持电脑和手机访问。

[官网](https://azathrix.github.io/AniTrack/) · [最新版本](https://github.com/azathrix/AniTrack/releases/latest) · [安装、升级和版本计划](docs/releases.md)

Windows 安装版选择 AniTrack-Setup.exe，免安装版完整解压 AniTrack-Portable.zip。进入「设置 → 系统维护」可检查更新。下文的容器部署步骤仅适用于服务器。

## 功能

- **媒体库**：海报/列表浏览、剧集与电影筛选、缺集状态、批量操作、季集与外部 ID 管理。
- **匹配与整理**：读取已有 NFO、解析中日英文件名、TMDB/Bangumi 候选匹配、逐文件季集修正、整理预览、关联字幕、Jellyfin NFO 与图片落盘。
- **下载**：多个 qBittorrent、Transmission、aria2 实例；种子上传/链接先预览文件树再下载，磁链直接提交；完成任务清理同时移除远端任务，始终保留文件及去重历史。
- **追番与补全**：网站追番默认每日 00:00 检查，只追创建后的新集；补全本季一次下载现有缺集。RSS/Mikan 保留独立筛选与下载器配置，两种来源共用集数去重。
- **发现**：Bangumi 热门与放送表；所有启用的 Kazumi 来源及已收集 RSS 聚合搜索，按来源展示海报。网站视频由内置 HTTP/FFmpeg 下载并自动归档，可选 Chromium 解析脚本页面。
- **播放**：封面直接播放本地视频，或全源搜索后选择网站线路与剧集；未入库作品也能播放。使用 ArtPlayer / hls.js，支持 HLS、HTTP 直链、倍速、全屏、画中画及本机播放进度；播放器独立封装，便于后续接入弹幕插件。
- **运行维护**：单管理员、明暗主题、首次配置引导、路径检查、持久任务、重启恢复、数据库备份、迁移前备份。
- **AI 超分**：NAS 派发任务，台式机 GPU 使用 Real-ESRGAN 动画模型处理；双击 `Start-Upscaler.cmd` 启动本机 Web 控制台，查看显卡、帧率、任务进度和日志，调整批量、线程及编码设置，保留控制台方便停止。支持下载归档后自动执行、作品/季/单集选择，结果校验后替换原片，离线自动重连。部署方式见 [台式机超分](docs/upscaling.md)。

扫描媒体库默认自动匹配入库，正常文件保留原位置，匹配疑问和异常进入整理待办。整理页支持按作品、季全选与折叠。RSS 追番、发现和补全下载在作品与季集已明确时，完成后自动整理归档；手动下载和接管任务进入整理待办，确认后归档。归档先移除下载器任务并保留文件，再移动到媒体库；下载器可单独配置做种目标。合集对应不明、目标冲突或执行失败转入人工处理。

## Docker Compose 启动

Windows 双击 `scripts/upload-nas.bat` 上传，NAS 上执行 `scripts/deploy-nas.sh` 部署到 **9527** 端口，见 [NAS 测试部署](docs/nas-testing.md)。默认使用 `/volume1/Assets3/Media` 和 `/volume1/docker/anitrick/data`。

需要 Docker Engine 与 Compose 插件。当前提供源码构建，镜像名 `anitrack:local` 是本地镜像，没有依赖未发布的镜像仓库。

```sh
cp .env.example .env
mkdir -p data/config data/media/downloads data/media/tv data/media/movies
# 将 1000:1000 改成 NAS 上媒体文件所属用户的 UID:GID。
sudo chown -R 1000:1000 data/config data/media
docker compose up -d --build
```

编辑 `.env` 中的 `CONFIG_PATH`、`MEDIA_PATH`、`PUID`、`PGID` 后，再在浏览器访问 `http://NAS地址:9527` 创建管理员。上面的权限命令只针对新建的示例目录；已有媒体应沿用 NAS 的用户与 ACL 设置。

配置向导顺序：

1. 添加 `/media/tv`、`/media/movies` 等媒体目录，并检查读写权限。
2. 设置 TMDB API Read Access Token。Bangumi 令牌可选，Jellyfin 连接可选。
3. 接入下载器、测试连接，填写下载器路径到应用路径的映射。
4. 设置本地下载目录 `/media/downloads`，添加 RSS 或导入 Kazumi 规则。
5. 扫描媒体，正常匹配结果直接在媒体库查看；仅需人工确认的项目进入“整理”。要移动、改名正常作品，可在媒体库勾选后预览；需要持续自动归档时再明确启用媒体库自动整理或创建追番规则。

详细说明见 [NAS 部署与备份](docs/deployment.md)、[使用与故障处理](docs/usage.md)。

## 可选浏览器解析

在 `.env` 中设置：

```dotenv
RESOLVER_URL=http://resolver:8090
RESOLVER_TOKEN=至少32位的随机密钥
```

然后运行 `docker compose --profile browser up -d --build`。解析容器不挂载媒体目录、不发布宿主机端口；主服务未启用它时仍可独立扫描、匹配、整理、下载和追番。

## 本地开发

Python 3.12+、Node.js 22+、pnpm 11.25.0。FFmpeg/ffprobe 在 Docker 中随镜像安装；本地开发要自行加入 PATH 才能读取完整媒体信息和下载 HLS。

```sh
python -m venv .venv
# 激活虚拟环境后：
python -m pip install -r backend/requirements.lock -e './backend[test]'
corepack enable
corepack prepare pnpm@11.25.0 --activate
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

另一个终端在项目根目录启动 API：

```sh
ANITRICK_ALLOWED_ROOTS=/你的媒体挂载目录 uvicorn app.main:app --host 127.0.0.1 --port 8080
```

PowerShell 使用 `$env:ANITRICK_ALLOWED_ROOTS='G:\Media'` 设置环境变量后启动同一条 `uvicorn` 命令。前端开发地址为 `http://127.0.0.1:5173`，`/api` 自动代理到 8080。多个允许目录用英文分号分隔。

本地预览库使用 `data/preview` 时，可分别在两个终端运行 `python scripts/run_preview.py resolver` 和 `python scripts/run_preview.py api`。解析服务依赖 `resolver/requirements.txt` 中的 Playwright；Windows 默认使用已安装的 Edge，并重新加载用户 PATH 中的 FFmpeg。共享密钥保存在预览配置目录的 `resolver.token`，不必手动复制。需要脚本解析的网站必须同时运行这两个服务；NAS 仍使用上面的 Compose browser 配置。

```sh
python -m pytest backend/tests -q
python -m ruff check --config backend/pyproject.toml backend/app resolver/server.py
python scripts/export_openapi.py
cd frontend
pnpm generate:api
pnpm build
```

浏览器测试：先在项目根目录运行 `python scripts/e2e_server.py`，再在 `frontend` 执行 `pnpm exec playwright install chromium` 和 `pnpm test:e2e`。测试服务使用临时目录与独立数据库，不访问实际媒体。Windows 可设置 `PW_CHANNEL=msedge` 使用本机 Edge。

## 结构与验证

前端为 React/TypeScript/Vite，使用 Tailwind CSS 与基于 Radix 的 shadcn/ui 组件；后端为 FastAPI、SQLAlchemy、Alembic 与 SQLite。单容器、单 Uvicorn worker，数据库调度器执行后台任务，无 Redis/Celery 依赖。

见 [模块与数据流](docs/architecture.md) 和 [验收记录](docs/verification.md)。CI 包含后端、浏览器，以及 `linux/amd64` / `linux/arm64` 原生容器构建、持久化重启和 Chromium 启动检查。

当前环境已验证后端固定样例和浏览器流程；真实 NAS 权限、Jellyfin 实际读取、三个下载器的具体安装版本、在线规则站点以及两种架构的镜像启动，需要在目标环境继续执行集成验收。仓库中的 CI 定义本身不代表这些检查已经运行成功。

本版不包含弹幕数据源、视频转码、多用户权限、Torznab 索引器和自动替换已有版本。播放依赖浏览器对视频编码的支持。Kazumi 实现依据公开规则格式独立编写，支持范围与依赖会在设置页展示。
