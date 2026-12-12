## AniTrack v0.2.0

- Windows x64 安装版和免安装 ZIP。启动直达首页，关闭窗口可继续在托盘运行。
- NAS 版保留管理员登录，提供 AMD64 和 ARM64 两种镜像。
- 内置下载支持分片补下、限流降并发、延迟恢复和已绑定的备用线路。播放支持预取、缓存及网络恢复。
- 在「设置 → 系统维护」检查正式版更新。Windows 下载后校验 SHA-256，再确认安装或打开 ZIP 所在目录。

### 选择文件

- `AniTrack-Setup.exe` 适合常用电脑。安装包未做代码签名，请核对发布地址和校验值。
- `AniTrack-Portable.zip` 请完整解压到新目录后运行 `AniTrack.exe`。两种客户端共用当前 Windows 用户配置。
- `compose.yaml` 用于服务器部署。先按[部署说明](https://github.com/azathrix/AniTrack/blob/v0.2.0/docs/releases.md#docker)配置挂载和权限。
- `AniTrack-Docker.zip` 包含 Docker 构建源码和配置，解压后可按 README 在本机构建。
- `SHA256SUMS.txt` 列出本次发布文件的校验值。

旧版服务器请先完整备份配置及媒体映射。早期不同架构的数据库未验证迁移兼容性，请先用独立目录试运行。客户端与服务器暂不自动同步。
