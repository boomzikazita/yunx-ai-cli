# 更新日志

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