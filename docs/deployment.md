# NAS 部署与备份

按本项目的群晖目录、9527 端口一键上传与部署，见 [NAS 测试部署](nas-testing.md)。

## 挂载布局

推荐把同一个 NAS 共享根目录一次挂载到 `/media`。这样下载区和媒体库的真实文件系统关系能够在容器内保留。

```text
/NAS本地磁盘/anitrick/config  → /config
/NAS共享/media               → /media
  downloads/                  /media/downloads
  tv/                         /media/tv
  movies/                     /media/movies
```

`/config` 包含 SQLite、密钥、设置、图片缓存和备份，应位于 NAS 本地磁盘。不要把运行中的 SQLite 数据库放到 SMB/NFS 挂载上。媒体目录可以跨文件系统，跨盘整理会先复制并校验，成功后才删除源文件。

首次创建目录后，按照 NAS 实际用户设置 `.env` 的 `PUID` 和 `PGID`。服务不会在启动时递归修改媒体文件权限。容器中的用户需要读取下载文件、创建目标目录、写入 NFO/图片以及删除已完成归档的源文件。

## 下载器路径映射

下载器与 AniTrack 可能看到不同路径。例如同一文件：

| 位置 | 路径 |
| --- | --- |
| NAS | `/volume1/media/downloads/episode.mkv` |
| qBittorrent 容器 | `/downloads/episode.mkv` |
| AniTrack 容器 | `/media/downloads/episode.mkv` |

在下载器设置中添加 `remote=/downloads`、`local=/media/downloads`，默认保存目录填下载器可见的 `/downloads`。路径映射采用最长目录前缀匹配，不能超出应用允许的挂载范围。

在容器中，`127.0.0.1` 指容器自身。下载器运行在另一容器时使用同一 Docker 网络上的服务名，或 NAS 的局域网地址。不要把宿主机上的 `localhost` 原样填入应用。

## 配置项

| `.env` | 默认 | 含义 |
| --- | --- | --- |
| `PORT` | `9527` | 宿主机 Web 端口 |
| `APP_IMAGE` | `anitrack:local` | 主服务镜像 |
| `RESOLVER_IMAGE` | `anitrack-resolver:local` | 浏览器解析镜像 |
| `CONFIG_PATH` | `./data/config` | 本地配置目录 |
| `MEDIA_PATH` | `./data/media` | 媒体共享根目录 |
| `MEDIA_CONTAINER_PATH` | `/media` | 容器内媒体根目录，可兼容现有挂载 |
| `PUID` / `PGID` | `1000` | 运行身份 |
| `TZ` | `Asia/Hong_Kong` | 时间与播出日期判断 |
| `SECURE_COOKIE` | `false` | 通过 HTTPS 访问时可设为 `true` |
| `RESOLVER_URL` | 空 | 可选解析服务地址 |
| `RESOLVER_TOKEN` | 空 | 主服务与解析服务共享的随机密钥 |

反向代理直接转发至应用 8080 端口即可；前端和 API 同源，无需额外 WebSocket 配置。开启 `SECURE_COOKIE=true` 后需使用 HTTPS 登录。

## 浏览器解析容器

1. 生成密钥，例如 `python -c "import secrets; print(secrets.token_urlsafe(32))"`。
2. 在 `.env` 配置 `RESOLVER_URL=http://resolver:8090` 和生成的 `RESOLVER_TOKEN`。
3. 运行 `docker compose --profile browser up -d --build`。

解析容器只允许公开 HTTP(S) 来源，并检查页面子请求；无媒体挂载，根文件系统只读，临时文件写入 tmpfs。默认单浏览器并发，内存上限 1 GB。它不负责绕过登录、验证码或 DRM。

## 启停、日志与升级

```sh
docker compose ps
docker compose logs --tail=100 anitrick
docker compose stop
docker compose up -d --build
```

主镜像内置 `/api/health` 健康检查。数据库结构升级由 Alembic 在启动时完成；发现版本变化时先生成 `/config/backups/before-migration-*.db`。启动失败时检查日志，不要通过清空配置目录来解决。

下载与发现改造使用迁移 `0002`。旧 RSS 保留配置；旧 Kazumi 绑定转成网站订阅，保留原检查间隔，首次检查仅建立追踪起点。新网站订阅默认按 `.env` 的 `TZ` 每日 00:00 检查；已创建订阅的时区可以在编辑网站追番中单独修改。内置 HTTP 和 HLS 共用本地下载目录，必须挂载且允许应用 UID 写入；主镜像同时包含 FFmpeg/ffprobe 与时区数据。

仅运行一个应用副本和一个 Uvicorn worker。后台任务在 SQLite 中保存，不需要额外调度容器。整理中断后可根据操作日志继续；外部下载请求在提交时中断、无法确认结果的任务会标为失败，要求核对远端任务后重试或接管。

## 备份与恢复

设置 → 系统维护 → 创建备份，会用 SQLite 在线备份接口生成一致快照。数据库内的连接凭据是加密的，完整恢复必须同时保留 `/config/secret.key`；只复制数据库无法解密已有凭据。

推荐停服务后备份整个 `CONFIG_PATH`，并单独备份媒体。恢复时：

1. 停止应用，保留当前配置目录副本。
2. 恢复对应数据库和同一份 `secret.key`，确保不存在另一时期的 `anitrick.db-wal` / `anitrick.db-shm` 混入恢复目录。
3. 检查 UID/GID、挂载与路径映射，然后启动服务。
4. 检查后台任务和下载器远端状态，再执行恢复或整理。

NFO 更新不再生成 `.nfo.*.bak` 文件，已有备份不会自动删除。数据库备份与升级前备份仍保留。

## 多架构镜像

Compose 在当前 NAS 架构上本地构建。若需要在其他机器构建并导入 NAS：

```sh
docker buildx build --platform linux/amd64 -t anitrack:local --load .
docker buildx build --platform linux/arm64 -t anitrick:arm64 --output type=docker,dest=anitrick-arm64.tar .
```

多架构仓库发布可使用 `docker buildx build --platform linux/amd64,linux/arm64 -t 你的仓库/anitrick:版本 --push .`；需自行配置仓库登录。这份项目未自动发布任何镜像。

### 拉取预构建镜像

仓库上传 GitHub 后，可手动执行 Actions → Publish images。它构建 amd64、arm64 镜像，以完整 Git 提交号为版本发布到 GHCR；普通提交不会触发发布。首次发布后需给 NAS 配置仓库读取权限（私有包先 `docker login ghcr.io`），或把镜像包设为公开。以下占位符需要替换为实际账号和已成功发布的提交号：

```sh
sudo sh scripts/deploy-nas.sh \
  --image ghcr.io/账号/anitrack:提交号 \
  --resolver-image ghcr.io/账号/anitrack-resolver:提交号
```

脚本保存镜像地址，下次执行会继续拉取镜像并启动，不在 NAS 安装编译依赖。拉取或权限检查失败时不替换正在运行的容器。需要回到上传源码构建时使用 `--build`。不使用浏览器解析可添加 `--without-browser`，此时无需解析镜像。

### 临时记录保留

服务每小时清理一次成功的下载同步、资源搜索记录（保留 7 天）和补全预览（保留 2 天，使用有效期仍为 24 小时）。失败任务、整理和超分记录、下载去重历史不自动删除。开启后台调度时执行清理。
