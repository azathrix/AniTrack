# AniTrack 双版本发布与升级

## Windows

Windows x64 用户可下载 [安装程序](https://github.com/azathrix/AniTrack/releases/latest/download/AniTrack-Setup.exe) 或 [免安装包](https://github.com/azathrix/AniTrack/releases/latest/download/AniTrack-Portable.zip)。免安装包需完整解压。打开 AniTrack.exe，无需 Docker、Python 或管理员账号。安装程序未做代码签名，可用 PowerShell 的 `Get-FileHash` 对照同一发布页的 `SHA256SUMS.txt`。

首次打开后，在「设置 → 媒体目录」通过文件夹按钮授权媒体库和下载位置。请选择具体目录，不能选整个磁盘。默认下载到 Windows 视频目录下的 AniTrack。关闭窗口后程序驻留系统托盘，右键托盘可完全退出。关机后追番及下载要等下次启动才会继续。

两种 Windows 包都使用当前用户的配置，免安装包不携带数据库。通过「设置 → 系统维护 → 配置目录」打开。手工迁移前退出程序并完整备份该目录，包括数据库、密钥和 folders.json。请勿将同一份数据库同时交给 NAS 和客户端写入。

FFmpeg、ffprobe、页面解析服务及本机超分服务随程序提供。需要运行网页脚本的来源会调用本机 Microsoft Edge。可选 GPU 超分需要 Vulkan 显卡及独立模型，把[官方 Windows 引擎](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.5.0)中的可执行文件、运行库和 models 目录放进配置目录下的 `gpu` 文件夹后重启。也可配置已有台式机节点。

「设置 → 系统维护 → 检查更新」读取 GitHub 正式版。下载安装程序或 ZIP 后，客户端对照发布资产的 SHA-256 校验文件。安装版需用户确认退出安装，免安装版需退出后解压到新目录。未联网时仍可使用本地库。更新不会自动删除媒体。

## Docker

[下载 compose.yaml](https://github.com/azathrix/AniTrack/releases/latest/download/compose.yaml)，在专用目录中创建 config 和 media 文件夹，并确保运行容器的用户有读写权限。在同一目录创建 `.env`，按 NAS 实际环境修改以下示例。

```ini
PUID=1000
PGID=1000
PORT=9527
CONFIG_PATH=./config
MEDIA_PATH=./media
```

```sh
docker compose pull
docker compose up -d
```

浏览器打开 `http://NAS地址:9527`，创建管理员。只在可信网络内开放。媒体库选择 `/media` 下的子目录，先建好下载目录并在设置中选择，例如 `/media/downloads`。需要网页脚本时配置 `RESOLVER_URL=http://resolver:8090` 和自行生成的至少 32 字符随机 `RESOLVER_TOKEN`，执行 `docker compose --profile browser up -d`。

服务器版仅检查更新，不授予应用 Docker 管理权限。升级时备份完整配置，保留原有路径、用户及环境变量，核对新版 compose.yaml 的镜像标签后重新拉取并创建容器。若回滚时数据库结构已变化，配套恢复升级前的配置备份。不要直接用新版覆盖旧架构的数据目录。

若 GHCR 镜像尚未公开，可以下载对应版本的源码，用仓库根目录的 compose.yml 和 Dockerfile 本地构建，详见 [README](../README.md)。

## 版本计划

| 阶段 | Windows 客户端 | Docker 服务器 |
|---|---|---|
| v0.2.0 | 单用户启动、托盘、目录选择、校验更新 | 管理员认证、镜像版本固定、检查更新 |
| v0.3 计划 | 外部播放器、播放兼容性和启动诊断 | 片源健康统计、下载诊断 |
| 后续探索 | 连接用户自己的 NAS、跨设备续看 | 设备授权、进度同步冲突处理 |

两端共用媒体库、下载、播放和追番代码。后续计划尚未定发布日期。

## 维护者发布流程

1. 同步后端、前端、桌面包和锁文件的版本，重新导出 API，更新 Compose 标签、官网和发布说明。运行 `python desktop/check_version.py` 与项目测试。
2. 在 Windows 构建机准备 Python 3.12、Node、带许可证的 FFmpeg 和 ffprobe。安装后端依赖、PyInstaller、Pillow 与 Playwright，构建 frontend。运行 `python desktop/build.py`，再到 desktop 执行 `npm ci`、`node node_modules/electron/install.js`、`npx --no-install electron-builder --win --x64 --publish never`。返回根目录执行 `python desktop/smoke.py`。
3. 先推送 main，再单独推送正式版标签。Stable release 按标签对应的提交分别构建客户端和两个多架构镜像，客户端通过启动验证后独立发布 Release 及校验文件。已有标签缺少附件时，可在 Actions → Stable release 选择 main 手动运行以补发尚未创建的 Release。更新发布工作流也会检查当前版本的标签，已有正式 Release 不会被覆盖。仓库需允许 Actions 写入 Packages 和 Releases，首次发布需核对两项 GHCR 包的公开可读性。
4. 在 GitHub 仓库的 Settings → Pages 使用 Deploy from a branch，选择 gh-pages 分支的根目录。Website 工作流同步静态页面和图标后请求重新构建。运行 `python site/build.py` 可在 .artifacts/site 预览产物。
