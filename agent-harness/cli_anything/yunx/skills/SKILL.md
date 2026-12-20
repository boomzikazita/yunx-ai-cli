---
name: cli-anything-yunx
description: 用 cli-anything-yunx 驱动 YunX（云析）的全部非 GUI 能力：解析/下载抖音·小红书·B站·快手·微博·AcFun·Pixiv，解析夸克/UC/迅雷/百度/139/123/115/光鸭/蓝奏分享，磁力/BT，GitHub，任务队列、多账号、历史、收藏、设置、公告、诊断导出。当用户要下载视频/网盘文件、查解析历史、管理下载任务或账号时使用。
---

# cli-anything-yunx（Agent 使用手册）

## 何时用

- 用户给一条抖音/小红书/B站/快手/微博/AcFun/Pixiv 链接，要内容或文件 → `video`
- 用户给网盘分享链接，要列目录/取文件 → `netdisk`
- 用户要磁力/BT → `magnet`；要 GitHub 文件/Release → `github`
- 用户问"下载到哪了/暂停/重试" → `task`
- 用户要管账号、看历史、收藏、改设置 → `account` / `history` / `favorite` / `settings`

## 铁律

1. **先 `--json`**：所有命令都支持 `--json`，Agent 一律用它消费，不要解析人类可读文本。
2. **先 resolve 再 download**：`video resolve` 确认标题/媒体条数，再 `video download`；批量用 `--batch-file`。
3. **网盘先 list**：`netdisk list <url>` 看文件与序号，再 `netdisk download --select 1,3`；`--allow-transfer` 是**写操作**（转存到自己网盘），没有用户明确同意不要加。
4. **失败看 exit code 与 stderr**：解析失败 = 非 0 + stderr 原因；不要重试同一 URL 超过 2 次（会加权风控）。
5. **不伪造**：命令没跑通就如实报「失败了、原因是什么」，不要用标题脑补内容。

## 常用配方

```bash
# 视频：看清单
cli-anything-yunx --json video resolve "<链接>"
# 视频：下载（默认存 settings.out_dir）
cli-anything-yunx --json video download "<链接>" --limit 1
# 视频：批量文件 + 只要视频
cli-anything-yunx --json video download --batch-file urls.txt --video-only
# 网盘：列 + 选
cli-anything-yunx --json netdisk list "<分享链接>"
cli-anything-yunx --json netdisk download "<分享链接>" --select 2,4 --out ~/下载
# 任务
cli-anything-yunx --json task list --status failed
cli-anything-yunx --json task retry 12 && cli-anything-yunx --json task run
# 自检
cli-anything-yunx --json doctor
cli-anything-yunx --json probe        # 抖音 + 小红书端到端
```

## 输出约定

- `--json`：结构化对象/数组；视频是 `{platform,id,title,media:[{kind,url,filename,headers,quality,size}]}`
- 任务：`{id,status,size,downloaded,error,...}`
- 非 JSON 模式只给人类摘要，不要用它做判断。

## 登录态

- 抖音：免登录（匿名 ttwid）。
- 小红书：需要 cookie；过期时让用户跑 `yunx-ai cookie-refresh`（从浏览器 profile 导出），再重试。
- 网盘：多数平台需要 cookie/token，用 `account add <platform> --value "<cookie>"` 写入。

## 已知边界

- 网盘 10 家适配器均为「按上游源码移植、未实测」，失败很常见，报错照实说。
- 不提供：内嵌播放器、托盘通知、剪贴板监听、多账号轮换取链（上游实验性）。
- 只用于个人自用与公开内容；不碰付费/私密/侵权场景。