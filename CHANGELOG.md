# 更新日志

## v0.5.0 — 多账号轮换（C1）与多源分片（C2）

- `netdisk download --multi-account`：同一批文件按账号轮换取链（对应上游实验性 C1）；
- `netdisk download --multi-source`：同一文件多账号各取一条直链，分片轮流走不同源（对应 C2，`extra.sources` 落库）；
- 引擎新增 `download_multi()`：多源分片 + 逐片 SHA-256 + 限速 + 可中断，与单源共用合并逻辑；
- 凭据覆盖上下文 `credential_override()`：不落盘，只在取链瞬间切换账号；
- 两个开关也可由 `settings multi_account_download / multi_source_download` 设默认。

## v0.4.0 — refine：暂停/递归/校验/worker

- `task pause` 支持**运行中暂停**（控制标记 + 分块边界检查，分片保留），`resume` 断点续传；
- 新增后台 worker：`task worker start|stop|status`（start_new_session，独立于父进程）；
- `netdisk download --recursive`（对提供 `list_dir` 的 5 家生效）与 `netdisk verify`（真实分享一键验证，本地记 verified）；
- 引擎分片级 SHA-256：下载时逐片计算，合并前逐片比对，不符删片；
- `download_speed_limit` 令牌桶限速；`task redownload` 清片重下；`video download --queue-only`；
- 设置键白名单（56 键）+ 数值范围校验（并发 1–10 / 线程 1–512）；
- 新增 `announcement show`（标注 viewCount+1 副作用）。

## v0.3.0 — CLI-Anything harness

- 新增 `agent-harness/`（按 [CLI-Anything](https://github.com/HKUDS/CLI-Anything) 规范）：`cli-anything-yunx` 命令组。
- 覆盖：`video` / `netdisk` / `task` / `account` / `history` / `favorite` / `settings` / `github` / `magnet` / `announcement` / `log` / `platforms` / `doctor` / `probe`。
- 新增本地状态库（sqlite）：任务队列（并发/重试/断点）、解析历史（1h 去重）、收藏（标签）、设置。
- 新增多账号库：主账号/备注/增删/删主补位/导出导入。
- 新增公告读取（上游公开接口）与诊断包导出（不含凭据）。
- 测试：10 条离线单测 + 8 项端到端实测（见 `agent-harness/cli_anything/yunx/tests/TEST.md`）。

## v0.2.0 — 全功能 CLI

- 新增 `video` 子命令：抖音 / 小红书 / 哔哩哔哩 / 快手 / 微博 / AcFun / Pixiv 七个平台统一入口。
- 新增 `netdisk` 子命令：夸克 / UC / 迅雷 / 百度 / 139 / 123 / 115 / 光鸭 / 蓝奏云 / 蓝奏云优享版 十个网盘适配器。
- 新增 `magnet` 子命令：磁力 / `.torrent` / ed2k 交给本机 P2P 引擎（aria2c 优先）。
- 新增 `github` 子命令：仓库信息 / 文件直链 / Release 资产 / 分支归档。
- 新增下载引擎：Range 分片并发、断点续传、HLS、DASH 合轨（ffmpeg 可选）。
- MCP 工具扩展为 `resolve` / `download` / `probe`。
- 补单元测试（链接识别与纯逻辑，离线可跑）与 GitHub Actions CI。
- 补齐 `LICENSE`（AGPL-3.0）、`DISCLAIMER.md`、`pyproject.toml`。

## v0.1.0 — 起步

- 抖音（匿名 ttwid + 分享页 SSR + 无水印 play 端点）、小红书（登录 cookie + SSR + 去水印原图）纯 HTTP 解析。
- CLI：`resolve` / `download` / `probe` / `doctor` / `cookie-refresh`。
- MCP server（stdio）。