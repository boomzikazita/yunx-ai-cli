# YUNX.md — 架构与生成 SOP（cli-anything-yunx）

本文件记录把 **YunX（云析）桌面应用**转成 agent-harness 的分析结论与映射规则，
供后续 `/cli-anything:refine` 迭代与补齐缺口使用。

## 1. 目标软件

- 上游：`tidain/YunX-Desktop`（Kotlin + Compose Desktop，AGPL-3.0，10k+ star）
- 能力域：网盘分享下载（10 家）+ 视频解析下载（7 家）+ 磁力/BT + GitHub + 下载引擎 + 账号/历史/收藏/设置
- 运行时特征：GUI 优先、内嵌 JCEF（登录/防爬）、无 CLI/HTTP 入口

## 2. 分析结论（GUI → CLI 的映射规则）

| 上游层 | 处理方式 | 本仓库实现 |
|---|---|---|
| `data/network/video/*Parser.kt` | 协议手法直接重写为 HTTP 调用 | `yunx_ai/douyin.py`、`xhs.py`、`media/*` |
| `data/network/*Api.kt`（10 网盘） | 端点/签名/加密逐条翻译 | `yunx_ai/netdisk/*` |
| `data/download/*` | 状态机与媒体处理按需复刻 | `yunx_ai/engine/download.py`、`agent-harness/.../core/engine.py` |
| `data/db/*` 实体 | 映射为 sqlite 表 | `core/state.py`、`core/accounts.py` |
| `ui/screens/*` | 不移植；界面动作 → 命令 | `cli.py` 命令组 |
| `ui/viewmodel/*` | 业务语义 → 命令参数/JSON 字段 | `cli.py` |
| JCEF 登录页 | 用「导出浏览器 cookie」替代 | `yunx-ai cookie-refresh` |
| 系统托盘/通知/主题/播放器 | 不移植（GUI 专属） | 文档中明确列为不覆盖 |

判定规则：
1. 能落到**一次或多次 HTTP 请求 + 本地文件操作**的，一律 CLI 化；
2. 依赖**窗口/系统集成**的（托盘、通知、剪贴板监听、内嵌播放器），不移植，写进 README 的能力对照表；
3. 依赖**用户交互**的（扫码登录），改成「外部产出凭据 → CLI 读取」；
4. 上游标注「实验性」且会**写云端**的（多账号轮换、多源分片），默认不实现，保留 `--allow-transfer` 这类显式开关。

## 3. 命令 → 上游函数映射

| 命令 | 上游入口（Kotlin） |
|---|---|
| `video resolve` | `VideoParseRepository.resolve` / `VideoParsers` |
| `video download` | `DownloadManager.enqueue`（逐媒体条目） |
| `netdisk list` | `ShareResolveRepository.resolveShareLink` |
| `netdisk download` | `ResolveViewModel` + `fetchDownloadLink` |
| `task *` | `DownloadManager`（enqueue/pause/resume/retry/remove） |
| `account *` | 各 `*AccountRepository`、`SecureAccountDaos`、`AuthBackupManager` |
| `history *` | 解析历史（`ResolveViewModel` 的去重窗口） |
| `favorite *` | 链接收藏 |
| `settings *` | `SettingsRepository`（键名见 `DEFAULT_*` 常量） |
| `github` | `GitHubApi` / `GitHubLinkParser` |
| `magnet` | `MagnetLink` / `GopeedEngine` |
| `announcement list` | `AnnouncementApi`（`/api/v1/announcements`） |
| `log export` | `DiagnosticLog` / `LogExporter` |

## 4. 状态模型

- **任务**：`queued → running → done | failed`，另有 `paused`（排队态暂停）与 `removed`。
  断点续传靠 `.partN` 分片文件长度；重试 = `failed → queued`。
- **历史**：同 URL 在 `dedupe_window_seconds`（默认 3600）内不重复写；超出 `history_limit`（200）自动裁剪。
- **账号**：`platform → accounts[]`，每项 `value/is_primary/remark`；删主自动把第一个升为主账号。
- **设置**：键名沿用上游语义（`max_concurrent_downloads=3`、`download_threads=32`、`quality=auto`、`out_dir`）。

## 5. 后端依赖策略（与 CLI-Anything 的「真实后端」口径）

- 解析层：直接打平台真实接口，**不做 mock**；
- 下载：真实 HTTP Range 分片；HLS 真拉分片；DASH 合轨调用真实 ffmpeg（可缺失，缺失时明确报错）；
- P2P：交给真实引擎（aria2c/gopeed），不内嵌；
- JCEF 类能力（需要浏览器的登录）：不模拟，改为读取外部浏览器 profile 的 cookie。

## 6. 测试与验证

- 单元（离线）：平台识别、状态库 CRUD、账号主备、CLI 冒烟 —— `cli_anything/yunx/tests/`
- 端到端（联网）：`video resolve`（B站/抖音）、`video download`（抖音 2MB 样例）、`announcement list`、`probe`
- 证据记录：`cli_anything/yunx/tests/TEST.md`

## 6.5 与上游的行为差异（有意偏离，不是 bug）

| 项 | 上游 YunX | 本 CLI | 原因 |
|---|---|---|---|
| 任务状态 | 5 个持久化整数：PENDING/DOWNLOADING/PAUSED/COMPLETED/FAILED | `queued/running/paused/done/failed/removed` | 语义对齐；`removed` 是本工具自加，便于 list 过滤 |
| 暂停 | `pause()` 对任意状态都写 PAUSED（会把 COMPLETED 改成已暂停） | 只允许 `queued → paused` | 上游是已知缺陷，不复制 |
| 中断恢复 | 启动时把 PENDING/DOWNLOADING 统一改成 PAUSED | 保留 `queued`，靠分片文件续传 | 我们无后台进程，用队列语义更直观 |
| 解析历史 | **无保留上限**（表会无限长） | 默认保留 200 条（`history_limit` 可调） | 主动加保护；上游也承认没有清理逻辑 |
| 公告 | 列表每次计入「客户端启动数」、详情让 viewCount+1 | 同（无法避免），文档标注副作用 | 只能如实提示，不轮询 |
| 设置键 | 无 VM 校验，直接读写 SharedPreferences | 56 键白名单 + 数值范围校验（1–10 / 1–512 等） | CLI 没有 UI 兜底，必须自己拦 |
| 分片规划 | `min(max(bySize, threads*8), max(1,total/256KB), 512)`，主池 70% + 弹性区 30% | 按 4MB 均分、并发 = 线程数 | 简化实现；大文件效率低于上游 |
| 限速 | 令牌桶 `download_speed_limit` | 已实现同语义（字节/秒，多线程共享） | 对齐 |
| 完成后关机 | 有（倒计时 60s 真关机） | **不实现** | 危险动作不该由 CLI 隐式触发 |

## 7. 已知缺口（下一步 refine 的方向）

已解决（v0.4.0）：

- ✅ 子目录递归：`netdisk download --recursive`，对提供 `list_dir` 的 5 家（baidu/pan115/quark/uc/xunlei）生效，其余明确报错；
- ✅ 分片级 SHA-256：下载时逐片算，合并前比对，不符删片；
- ✅ 运行中暂停：`task pause` 写控制标记，下载器在下一个分块处停下（分片保留），`resume` 后从断点续；
- ✅ 后台 worker：`task worker start/stop/status`（start_new_session，父进程退出不影响）；
- ✅ 真实分享验证：`netdisk verify <platform> --url <分享链接>`，通过后本地记 `verified.<platform>`，`platforms` 显示来源（code/local）；
- ✅ 限速：`download_speed_limit`（字节/秒，多线程共享令牌桶）；
- ✅ 重下：`task redownload`。

仍未做：

1. 10 家网盘的真实账号验证——只能由持有账号的人跑 `netdisk verify`，代码侧不改 `verified`；
2. Live Photo 合成（动图降级存静图）；
3. DASH 断点与重试、HLS 断点（上游也没有），HLS 分片串行；
4. 「完成后关机」「下载时防休眠」不移植（前者危险、后者是 GUI 进程能力）；
5. C1/C2 已实现但**未经真实多账号实测**（需要至少两个同平台账号），且多源任务元数据未加密。