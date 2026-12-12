# 台式机 AI 超分

NAS 负责排队、传片、检查结果和写回；台式机负责 GPU 超分。两台机器通过 HTTP 传文件，不需要共享挂载路径。当前引擎为 [Real-ESRGAN ncnn Vulkan](https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan)，可选择 AnimeVideo-v3 或 Real-ESRGAN Anime 6B，支持 NVIDIA、AMD、Intel 的 Vulkan GPU。模型生成的是增强画面，不等于找回原生高清素材。

## 台式机启动

### Windows Web 控制台（推荐）

双击根目录 `Start-Upscaler.cmd`，会启动服务、保留控制台并自动打开 `http://127.0.0.1:8092`。
当前项目使用 `.venv` 中的 Python；首次安装时先创建虚拟环境并安装 `upscaler/requirements.txt`。
Web 面板仅在本机开放，NAS 仍连接 `http://台式机IP:8091`。在页面复制 NAS 地址和节点令牌，填入 NAS 的「设置 → AI 超分」。
原有令牌、任务和 NAS 配置可以继续使用。

关闭网页不会停止服务；在启动控制台按 `Ctrl+C` 会停止服务和处理进程。关闭控制台也会终止所属的 GPU / FFmpeg 子进程。
中断的视频保留原片，下次启动从头处理。页面的「停止服务」只停止节点，控制台和设置页面继续可用。
如果检测到另一个命令行节点，页面会提示并显示任务，需先关闭原控制台才能接管，不会自动终止它。

页面显示处理阶段、帧数、处理速度、预计剩余时间、编码器、GPU 信息及日志。先停止服务，再修改并保存设置，启动后生效。

「超分模型」可在以下两项之间切换，性能预设不会改变所选模型：

- **Real-ESRGAN AnimeVideo-v3**（`realesr-animevideov3`）：轻量动画视频模型，原生支持 2 / 3 / 4 倍；旧配置继续使用此模型。
- **Real-ESRGAN Anime 6B**（`realesrgan-x4plus-anime`）：测试对比图的第三列，线条更细，部分背景纹理可能更平滑。
  固定先放大 4 倍，再用 Lanczos 缩到目标分辨率。例如 360p → 1080p 会先生成 1440p 中间帧。
  更耗算力、显存和缓存空间，建议从分块 256、GPU 处理线程 1 开始；增加线程不保证提速。

启动时仅检查所选模型的文件；缺少文件会显示具体文件名。模型名会随任务进度保存，历史任务不会因后续切换而改名。

| 设置 | 默认值 | 调整作用 |
| --- | --- | --- |
| 性能预设 | 均衡 | 保守减少缓存和并行，高速增加批量和 GPU 处理线程；不改变超分模型 |
| 每批帧数 | 96 | 可选 24～384；较大批次减少引擎重复启动，但增加缓存占用 |
| 缓存批次数 | 3 | 可选 2～4；让解码、超分和编码交叠，限制同时缓存的批次数 |
| GPU 分块 | 256 | 可选自动、64、128、256、512；较大分块可能更快，也需要更多显存 |
| 编码器 | 自动 | 实测 NVENC 可用时使用 NVIDIA H.264，否则使用 CPU x264；可手动指定 |
| 编码质量 | 18 | 可选 14～30，数值越低文件通常越大；NVENC CQ 和 x264 CRF 不代表相同画质 |
| CPU 编码预设 | fast | 仅 x264 生效；更慢的预设通常压缩效率更高 |
| 加载 / GPU / 保存线程 | 2 / 2 / 4 | 高级设置；增加线程未必更快，可结合帧率观察 |

高级设置还可指定监听地址、节点端口、引擎路径和 Vulkan GPU 编号。设置保存在 `data/upscaler/desktop.json`，
Web 服务日志保存在 `data/upscaler/web.log`，任务引擎日志可在页面查看。没有自动注册开机启动。

源码启动：`.venv\Scripts\python.exe -X utf8 -u scripts\run_upscaler_web.py`。
可用 `--no-browser` 禁止自动打开浏览器，`--port` 修改本机面板端口。

### Windows 超分客户端（本地文件）

双击项目根目录的 **`Anitrick-Upscaler-Client.exe`**，或 `Start-Upscaler-Client.cmd`。
这是独立的 Python 桌面客户端，调用现有超分节点；不会启动另一套服务或在客户端运行模型。
EXE 可单独复制到另一台 Windows 电脑使用，无需安装 Python、FFmpeg 或显卡依赖。

1. 服务端先用 `Start-Upscaler.cmd` 启动现有服务。
2. 客户端填写节点地址和令牌，点击「测试连接」。本机用 `http://127.0.0.1:8091`；其他电脑填写
   `http://服务端局域网IP:8091`，网络及防火墙需允许访问节点端口。`8092` 是管理面板端口。
   与服务端放在同一项目目录时，首次启动会自动读取本机地址和令牌。
3. 选择一个或多个 MP4 / MKV 视频、保存目录及目标画质，然后「开始处理」。目标支持 720p / 1080p / 1440p / 2160p。
4. 选中任务可查看处理信息、取消、重试或打开结果目录。客户端按队列提交，与 NAS 共用服务端的单 GPU 队列。

模型沿用服务端当前设置，连接成功后显示名称；切换模型仍在服务端 Web 面板操作。
结果使用 `原文件名.目标高度p.任务短编号.mp4或mkv` 另存，**不会覆盖原片或已有文件**。
原片上传和结果下载均校验 SHA-256，结果保存成功后才删除该任务的服务端缓存。
取消仅影响本客户端提交的任务，不会取消 NAS 的任务。「清理已完成」只清理客户端记录。

断线会自动重连；关闭客户端不会取消服务端已接收的任务。再次打开时使用原任务 ID 恢复查询并取回结果，
新版节点和客户端支持断点续传。上传按服务端已接收的字节继续，取回按本地部分文件请求剩余内容。如果旧节点不支持续传则从头传输，完成后仍校验完整文件。处理失败、鉴权错误、磁盘或校验错误需要修正后选中任务点击「重试」。
修改令牌后重试，会更新同一服务地址的选中任务的凭据；任务不会因修改地址而被移到其他服务。
设置与任务记录保存在 `%LOCALAPPDATA%\Anitrick\UpscalerClient\client.json`，令牌使用 Windows DPAPI 加密，
仅当前 Windows 用户可解密。不要复制个人数据目录给其他电脑，复制 EXE 即可。

源码运行与打包：

```powershell
python -m pip install -r upscaler/requirements-client.txt
python scripts/run_upscaler_client.pyw
# 在 Windows 上构建独立 EXE
python -m pip install pyinstaller==6.22.0
python scripts/build_upscaler_client.py
```

`--data-dir 路径` 可为源码入口或 EXE 指定独立的客户端配置目录。
`python -m pytest upscaler/test_client.py -q` 验证传输、恢复、取消和文件保护；
`python scripts/upscaler_client_smoke.py` 使用独立临时端口及任务目录验证真实 6B、HTTP 传输和 Tk 控件，
需要 `.artifacts/model-switch-smoke/source.mp4` 的 360p 短样例。测试不会接管日常服务或使用用户媒体库。

### 旧 Windows 窗口程序

下面保留旧版窗口的使用和构建方式；现有 EXE 尚未重新打包，不包含本轮 Web 和流水线优化，日常请使用上述启动脚本。

双击项目根目录的 `Anitrick-Upscaler.exe`，点击「启动服务」。默认允许局域网访问，端口为 8091。
在窗口中复制「NAS 连接地址」和「节点令牌」，填入应用的「设置 → AI 超分」，再选择「保存并测试连接」。
多网卡机器可在地址下拉框选择 NAS 可访问的 IP。Windows 防火墙需要允许 NAS 访问所设 TCP 端口。

窗口提供：启动 / 停止、模型和 FFmpeg 检查、缓存盘可用空间、NVIDIA 显卡占用 / 显存 / 温度（可读取时）、
任务进度、错误详情、引擎日志和服务日志。非 NVIDIA 显卡仍由 Vulkan 引擎处理，窗口不显示其实时遥测。
任务由 NAS 派发和管理；已完成且被 NAS 取回的任务会自动从节点清理。

最小化窗口会继续运行，退出窗口会停止服务。未完成的当前视频保留，下次启动时从头处理。
「节点设置」可以保存监听地址、端口、引擎路径、Vulkan GPU 编号，以及「打开程序时自动启动服务」；
此选项不会注册 Windows 开机启动或系统服务。重复双击会返回已打开的窗口。
不要同时运行旧版命令行节点；窗口检测到旧节点或端口占用时会显示错误，不会强制结束其他进程。

程序沿用 `data/upscaler/node.token` 和 `data/upscaler/tasks`，设置保存到 `data/upscaler/desktop.json`，
日志保存到 `data/upscaler/desktop.log`（自动轮转）。EXE 内置 Python 和窗口依赖，模型和 FFmpeg 仍在外部。
请将 EXE 保留在项目根目录，旁边保持 `data/upscaler/bin` 中的引擎及 models 目录；FFmpeg / ffprobe 可放入
同一 bin 目录，或安装到系统 / 用户 PATH 中。

从源码启动：`.venv\Scripts\pythonw.exe scripts\run_upscaler_gui.pyw`。
重新生成 EXE：

```powershell
.venv\Scripts\python.exe -m pip install -r upscaler/requirements-build.txt
.venv\Scripts\python.exe scripts/build_upscaler_gui.py
```

打包使用 [PyInstaller 的窗口模式](https://pyinstaller.org/en/stable/usage.html)，输出为项目根目录的
`Anitrick-Upscaler.exe`；模型、令牌、任务和个人设置不会打入 EXE。

### 命令行启动

1. 安装 Python 3.12、FFmpeg（包含 ffprobe）和显卡驱动。
2. `python -m pip install -r upscaler/requirements.txt`。
3. 从 [官方发布页](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.5.0) 下载对应系统的 ncnn Vulkan 包。Windows 将压缩包内容解压到 `data/upscaler/bin`，其中包含 exe 和 models 目录。
4. 本机测试：`python scripts/run_upscaler.py`。NAS 远程使用时：`python scripts/run_upscaler.py --host 台式机局域网IP`，默认端口 8091；Windows 防火墙只向 NAS 所在局域网放行此端口。保持启动窗口运行即可，不会自动设置开机启动。
5. 应用「设置 → AI 超分」填 `http://台式机IP:8091`，令牌填写本地 `data/upscaler/node.token` 文件内容，先「测试连接」再「保存设置」。测试不会保存配置。令牌不能公开；服务不要直接暴露公网，跨网络使用 VPN 或带 TLS 的私有连接。

Linux 可使用 `--engine /实际目录/realesrgan-ncnn-vulkan`。`--gpu` 可以指定 Vulkan GPU 编号（注意它不一定等于 nvidia-smi 编号）；默认由引擎选择。命令行用 `--model realesrgan-x4plus-anime` 选择 6B，省略则使用 AnimeVideo-v3。NAS 的主镜像仍只需 FFmpeg，无需 NVIDIA 驱动或 GPU 依赖。

## 日常操作

- 默认目标 1080p；设置中可改为 720p、1440p、2160p。高于或等于目标的文件会跳过。
- 开启「网站视频下载归档后自动超分」仅影响此后内置 HTTP/HLS 下载归档的文件，不会自动处理已有整库。
- 媒体库打开作品，点击「匹配」旁的「AI 超分」按钮，可全选作品、一季或单集。支持已匹配或已归档的 MP4 / MKV 文件；文件仍由下载器管理时需先整理。确认后关闭选集窗口。
- 侧栏「超分」统一查看任务，支持筛选、分页、批量重试、取消和完成记录清理。清理不删除视频。节点同时处理一个 GPU 任务；连接中断后按 2～15 分钟退避间隔自动重连，鉴权、模型处理和校验失败需修正后手动重试。
- 目标最多为原片高度的 4 倍，保持画面比例。当前支持单视频轨、恒定帧率、方形像素、8-bit SDR；不兼容的 HDR、10-bit、变帧率或特殊时间偏移会报明原因并保留原片。

## 文件与恢复

服务端 Web 面板支持对单个任务「取消任务」，运行中会先停止引擎，再释放该任务的原片副本、结果与缓存。
节点停止时也能取消排队任务，无需先启动 GPU。面板显示 Anitrack / Windows 客户端来源及文件名；两者共享节点，
Anitrack 列表为空并不代表客户端没有任务。取消记录不再占用面板列表，但节点保留轻量状态供发送端确认，避免重连后自动重做。

Anitrack 会每 30 秒检查自己已完成、已取消或已清理的记录并清理对应节点任务；断线或节点拒绝删除时会保留待清理状态并重试。
未清理的失败任务保留结果，便于重试取回。新提交任务记住原节点连接，修改设置后不会把清理请求发给另一个节点。
对账只处理 Anitrack 自己的任务 ID，不会清掉 Windows 客户端任务。在节点取消的任务会同步为发送端的「已取消」。

台式机默认每批处理 96 帧，最多缓存 3 批，解码、GPU 超分和编码交叠执行，避免一次展开整集图片。它仍需要原片、输出视频及缓存图片的空间；NAS 需要存放完整新视频的空闲空间。默认自动选择 H.264 编码器、质量值 18，音轨、字幕和附件保持原编码，最终大小可能比原片大。

原片传输和结果取回都校验 SHA-256；台式机完整解码检查输出，NAS 再检查分辨率、画面比例、时长和音轨数量。通过后才在原文件所在目录原子替换，保留文件名及 NFO。失败、中途断线或磁盘不足时不提前删除原片。取消不影响原片；进入最后写回阶段后不能取消。

NAS 重启会恢复队列；台式机重启会从头重做中断的视频。原片在处理期间发生变化时拒绝覆盖。完成任务会清理台式机的该任务缓存，连接失败时可能保留缓存供重试。长期不再需要的失败任务缓存可在确认任务已停止后删除 `data/upscaler/tasks/对应任务ID`。密钥及任务缓存均在 `data/upscaler`，模型许可证随官方包保留。

## 验证

`python scripts/upscale_smoke.py` 需要本机节点已运行和官方包内的 onepiece_demo.mp4。它在 `data/upscale-smoke` 建立独立数据库与两秒样例，实际执行 GPU 540p → 1080p、HTTP 传输、结果校验、原子替换。不会修改用户媒体库；输出的样例可用于查看效果。网页测试使用固定样例，真实 GPU 测试独立记录。


## 作品设置与原片保留

- 更新 NAS 和台式机节点后，打开作品的「更多 → AI 超分」。可以单独选择目标高度和模型，点「保存作品设置」后应用于该作品后续手动与自动任务。已排队任务沿用入队时的配置。新建任务如指定了模型，节点必须确认使用该模型才允许写回。
- 节点空闲时可勾选视频并点「预览首个选中视频」。NAS 提取片长 25% 和 65% 处的两帧，台式机使用所选模型处理。预览无需替换原片，也不包含最终视频编码的影响。
- 排队任务可以置顶，不中断当前视频。节点报告速度后，在运行任务所在页按同作品、同季、同目标高度和同模型的待处理集数估算剩余耗时。不同集的时长和画面复杂度会影响估算。断点续传适用于原片上传和结果取回，GPU 中断后的帧计算仍从头开始。
- 「设置 → AI 超分 → 保留原片天数」默认为 0，可填 1 到 365。启用后替换前会在同目录保留名为 `.<任务ID>.original.mp4` 或 `.<任务ID>.original.mkv` 的隐藏原片。文件系统必须支持硬链接，否则停止写回。保留期间原片和新片均占用空间。
- 每小时检查到期备份，仅在任务已完成、原路径仍有视频且备份通过原片摘要校验时清理。若需要恢复，先停止相关任务，将增强版另存，再把备份复制为原文件名，重新扫描媒体库。
