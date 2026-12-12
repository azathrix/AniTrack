# 模块与数据流

## 模块化单体

```mermaid
flowchart LR
  Web[React Web UI] --> API[FastAPI /api/v1]
  API --> DB[(SQLite)]
  API --> Jobs[持久任务调度器]
  Jobs --> Scan[扫描与身份匹配]
  Jobs --> Subscribe[订阅与缺集筛选]
  Jobs --> Transfer[下载协调]
  Jobs --> Organize[整理预览与执行日志]
  Scan --> Metadata[TMDB / Bangumi 适配器]
  Subscribe --> Resource[RSS / Kazumi 适配器]
  Resource --> Resolver[可选 Chromium 容器]
  Transfer --> Clients[qBittorrent / Transmission / aria2]
  Transfer --> FFmpeg[FFmpeg HLS]
  Organize --> Files[媒体、字幕、NFO、图片]
  Organize --> Jellyfin[可选 Jellyfin 刷新]
```

主进程包含 API、后台调度和静态文件服务。网络适配器为异步实现；文件校验和移动在工作线程执行，避免长时间阻塞事件循环。后台按任务类型分别限制并发。下载通道默认同时运行 2 个任务，扫描、整理与归档共享单并发通道。内置下载在长时间断网或限流时将恢复时间写入任务并释放下载位置，重启后按原时间继续。

| 模块 | 职责 |
| --- | --- |
| `main.py` / `schemas.py` | REST、身份校验、输入输出、组合业务入口 |
| `models.py` / `db.py` | 关系模型、事务、SQLite 参数、迁移及升级备份 |
| `security.py` / `paths.py` | 管理员会话、凭据加密、挂载边界、无覆盖移动 |
| `media.py` | 文件名解析、ffprobe、扫描、身份绑定、季集状态 |
| `matching.py` / `review.py` | 按作品自动匹配、目录季号、保留人工修正；独立计算待办及导航数量 |
| `providers.py` | 元数据协议、TMDB 与 Bangumi、响应缓存 |
| `resources.py` | RSS、Kazumi XPath/JSON、HTTP 与浏览器解析接口 |
| `downloaders.py` | 下载器协议、能力声明与各下载器差异 |
| `transfers.py` / `torrents.py` | 下载去重、种子预览与暂停选文件、状态同步、完成交接、HTTP/HLS |
| `search.py` / `websites.py` | 限并发聚合搜索、网站快照、一次补全、追踪起点与每日时区调度 |
| `subscriptions.py` | RSS 过滤、明确来源绑定、缺集筛选 |
| `organizer.py` / `nfo.py` | 预览、操作日志、断点恢复、NFO 合并和图片 |
| `jobs.py` | 数据库任务、限并发调度、重启恢复、周期执行 |

适配器以普通方法和结构化数据协作，没有框架级插件加载器。新增下载器实现 `tasks/add/files/action/configuration` 并注册能力；新增元数据来源实现 `search/detail`。浏览器服务只返回解析后的媒体 URL、类型和请求头，不直接写 NAS 文件。

## 数据模型

`Work → Season / Episode` 描述作品结构；`MediaFile` 描述磁盘事实；`ExternalIdentity` 的提供方、媒体类型、层级和来源 ID 共同确定身份。季集来源 ID 存储在相应季集记录上。

`EpisodeMapping` 将绝对集号或资源来源编号映射到作品的季集。不同来源的编号不会因为数值一致就混用；人工绑定不会被扫描按名称重新推断覆盖。

`DownloadTask` 通过 `resource_key` 和可空的 `episode_key` 两个唯一约束去重。失败/取消释放活动集号占用；自动来源还检查历史作品/季/集记录，不重复创建失败任务，手动修复重试时再次检查。`cleaned_at` 软清理保留历史去重，远端移除成功后才隐藏本地记录。`TorrentPreview` 保存 24 小时临时种子清单，确认时幂等关联正式任务。

`Subscription.kind` 明确区分 RSS 与 Kazumi。网站绑定来源页、线路与链接锚点、映射和 baseline；新订阅按本地时区每日零点执行，旧网站订阅保持 interval。`Episode.source_info` 保存来源证据及资料待补齐标记；后台补元数据并更新已归档的单集 NFO，不重命名文件。迁移 0002 会先备份，再将旧 filters.kazumi 拆为网站订阅，首次检查只建立起点。

`OrganizationPlan` 保存预览条目与逐操作状态、大小、修改时间和摘要。`Job` 保存执行状态、次数、进度与结果；数据库升级使用随 wheel 打包的冻结迁移定义，避免旧迁移随着当前模型改变。

文件已匹配不等于需要整理。`/files?review=true` 返回需要人工处理的项目，原因包括匹配未确认、未知季集、文件缺失、归档异常、手动预览或下载后的归档确认；导航计数使用相同规则。成功归档排除在待办之外，完整文件记录保留在媒体库。正常扫描默认不创建整理计划，既有数据库无需重新移动文件即可采用该待办规则。

## 文件安全与恢复

路径先解析为实际路径并验证允许的挂载根目录。预览验证目标、源文件状态、读写权限和跨盘空间，不对冲突静默覆盖。

同文件系统通过无覆盖的链接后移除源目录项实现移动；不支持该能力或跨盘时使用临时文件复制、SHA-256 校验后落盘并删除源文件。最终只保留归档文件，不提供持续硬链接整理模式。操作摘要在移动前记录，重启后只能在内容与摘要一致时接续。

下载器任务与文件移动的交接顺序：下载完成 → 达到做种策略 → 暂停 → 记录完成文件 → 按来源自动归档或人工确认 → 移除远端任务且保留文件 → 执行整理。`DownloadInput.origin` 区分手动下载、资源搜索（发现/补全）和订阅，持久保存在任务 details 中。后两者只有作品、目标季集及媒体库明确时才标记自动归档；媒体库扫描开关不参与下载策略。旧订阅任务的 auto_organize 标记继续生效，旧手动任务不会自动升级策略。完成登记幂等，合集、映射冲突或执行失败进入待办，正常 ready_to_archive 不进入人工队列。扫描避开远端仍持有的文件；下载器无法连接时暂停该次扫描的自动整理。

正常退出会取消执行中的异步任务并保留状态。外部下载提交的不确定结果不盲目自动重发；整理任务则按照已保存日志继续。

## 前端交互

固定导航与统一搜索；媒体使用海报、文件使用表格。TanStack Query 负责请求状态和任务轮询，耗时 API 返回任务 ID。匹配界面按原文件、候选海报、身份与季集三列组织，手机纵向排列。整理预览可修改本次命名并自动重新计算路径。

认证使用 HttpOnly/SameSite Cookie；修改请求带自定义请求头，后端校验。下载器密码与第三方令牌不在普通配置接口中回显。数据库加密密钥保存在配置卷，升级与恢复必须保留。

`scripts/export_openapi.py` 导出 OpenAPI，`pnpm generate:api` 生成前端类型文件。版本一的复杂第三方适配器数据保留可扩展字典，公共输入模型与作品输出有明确的 OpenAPI 定义。
