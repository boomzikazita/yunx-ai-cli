# cli-anything-yunx

> [YunX（云析）](https://github.com/tidain/YunX-Desktop) 的**全部非 GUI 能力**做成命令行：
> 视频 7 平台、网盘 10 家、磁力/BT、GitHub、任务队列、多账号、历史、收藏、设置、公告、诊断导出。
> 产出遵循 [CLI-Anything](https://github.com/HKUDS/CLI-Anything) 的 agent-harness 规范，带 `--json`、REPL 与测试。

## 安装

```bash
cd yunx-ai          # 本仓库根目录（引擎 yunx_ai 在这里）
uv venv .venv --python /usr/bin/python3
uv pip install --python .venv/bin/python -e . -e agent-harness
ln -sfn "$PWD/.venv/bin/cli-anything-yunx" ~/.local/bin/cli-anything-yunx
cli-anything-yunx --help
```

要求：Python 3.10+、Click 8。引擎包 `yunx-ai` 必须先装（`pip install -e .` 在仓库根）。

## 命令总览

| 命令组 | 覆盖的 YunX 功能 | 对应上游入口 |
|---|---|---|
| `video resolve/download` | 7 平台解析、图集/分轨下载、批量文件 | ResolveScreen / VideoResultSection / VideoParseRepository |
| `netdisk list/download/verify` | 10 家分享解析、取链、`--select`、`--recursive`、`--allow-transfer`、`--multi-account`(C1)、`--multi-source`(C2)、真实分享一键验证 | ShareDetailScreen / *ResolveRepository |
| `task list/show/run/pause/resume/retry/redownload/remove/clean/worker` | 任务队列、并发、限速、断点续传、失败重试、重下、**运行中暂停**、后台 worker | DownloadManager / DownloadScreen |
| `account list/add/remove/set-primary/remark/export/import` | 多账号、主账号、备注、删主补位、备份导出导入 | 各登录页 / SecureAccountDaos / AuthBackupManager |
| `history list/clear` | 解析历史、1 小时去重、保留上限 | 解析历史（ResolveViewModel） |
| `favorite list/add/remove` | 链接收藏与标签 | 收藏夹 |
| `settings list/get/set` | 并发、线程、目录、画质 | SettingsRepository |
| `github` | 仓库/文件/Release/归档 | GitHubApi / DownloadManager |
| `magnet` | 磁力 / `.torrent` / ed2k | GopeedEngine / MagnetLink |
| `announcement list` | 应用内公告（只读） | AnnouncementApi |
| `log export` | 诊断包（不含凭据） | DiagnosticLog / LogExporter |
| `platforms` / `doctor` / `probe` | 能力清单与自检 | — |

## 队列 / 后台 / 暂停

```bash
cli-anything-yunx video download "<链接>" --queue-only     # 只入队
cli-anything-yunx task worker start                        # 后台 worker（start_new_session）
cli-anything-yunx task pause 3                             # 运行中也可暂停：下个分块处停，分片保留
cli-anything-yunx task resume 3 && cli-anything-yunx task run
cli-anything-yunx task worker status / stop
```

分片带 SHA-256：下载时逐片算摘要，合并前逐片重算比对，不符即删片重下。

### 多账号轮换（C1）与多源分片（C2）

```bash
# C1：同一批文件按账号轮换取链（需该平台有 ≥2 个账号）
cli-anything-yunx netdisk download "<分享>" --multi-account
# C2：同一个文件由多个账号各取一条直链，分片轮流走不同源（需 ≥2 个账号）
cli-anything-yunx netdisk download "<分享>" --multi-source --select 1
```

两者都只做「读分享 + 取直链」，**不转存、不占你的网盘空间**；上游 C1 还会检查各账号剩余空间（因为它是转存流程），
本工具不做转存，所以跳过该检查。也可以在 `settings set multi_account_download true` 里设为默认。

## 三种用法

```bash
# 1) 人类可读
cli-anything-yunx video resolve "https://www.bilibili.com/video/BV1GJ411x7h7" --summary

# 2) Agent / 脚本：JSON
cli-anything-yunx --json video resolve "<链接>"

# 3) 交互式 REPL（直接运行）
cli-anything-yunx
```

## 数据与凭据

- 数据目录：`$YUNX_AI_HOME`（默认 `~/.cache/yunx-ai`）
  - `state.db`（600）：任务 / 历史 / 收藏 / 设置
  - `creds.json`（600）：多账号凭据（明文，见 [DISCLAIMER](../../DISCLAIMER.md)）
  - `ttwid.txt`、`xhs_cookie.txt`：抖音匿名令牌 / 小红书登录态
- 小红书 cookie 过期时：`yunx-ai cookie-refresh`（从浏览器 profile 导出）。

## 与上游的功能对照（未 CLI 化的部分）

| YunX 能力 | 本 CLI | 说明 |
|---|---|---|
| 视频/内嵌播放器 | ❌ | 只输出直链，播放交给本机播放器 |
| 剪贴板分享链接检测 | ❌ | GUI 事件；可用 `pbpaste`/`xclip` 接管道 |
| 系统托盘 / 桌面通知 | ❌ | GUI 专属 |
| 主题/外观/动效 | ❌ | GUI 专属 |
| 分片级 SHA-256 校验、Live Photo 合成 | 部分 | 引擎支持合轨；校验与动图合成未移植 |
| 多账号 C1/C2（轮换取链/多源分片） | ❌ | 上游标注实验性，未移植 |

## 许可与声明

AGPL-3.0。非 YunX 官方项目；与上游作者无隶属关系；实现按行为重写，未复制 Kotlin 代码。
使用边界见仓库根 [DISCLAIMER.md](../../DISCLAIMER.md)。