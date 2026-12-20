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

## 7. 已知缺口（下一步 refine 的方向）

1. 网盘 10 家全部 `verified=False`，需要真实账号逐个实测并改标记；
2. 子目录递归下载：适配器 `list_dir` 只在部分平台实现，CLI 目前只列根目录；
3. 分片级 SHA-256 校验、Live Photo 合成未移植；
4. `task pause` 只暂停排队态，运行中任务无法优雅暂停（上游有真正的暂停/续传）；
5. 上游实验性的多账号轮换取链、多源分片未实现。