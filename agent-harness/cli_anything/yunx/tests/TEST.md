# TEST.md — cli-anything-yunx 测试计划与结果

> 记录规则：只写**实际跑过**的结果；没跑过的写「未执行」。

## 1. 单元测试（离线，不联网）

命令：

```bash
cd <repo>/yunx-ai
PYTHONPATH=$PWD:$PWD/agent-harness YUNX_AI_HOME=/tmp/yunx-test \
  python3 -m unittest discover -s agent-harness/cli_anything/yunx/tests -t agent-harness -v
```

| 用例 | 覆盖点 | 结果 |
|---|---|---|
| `test_video` | 8 条视频链接 → 平台识别（抖音/小红书/B站/快手/微博/AcFun/Pixiv） | ✅ |
| `test_netdisk` | 10 条网盘链接 → 平台分派 + `client.parse/direct` 存在性 | ✅ |
| `test_settings_defaults_and_set` | 默认值、读写 | ✅ |
| `test_task_lifecycle` | 任务入队→状态迁移→统计→清理 | ✅ |
| `test_history_dedupe` | 1 小时窗口去重 | ✅ |
| `test_favorites` | 收藏增删 + 标签过滤 | ✅ |
| `test_multi_account` | 多账号、主账号切换、删主自动补位 | ✅ |
| `test_help_and_platforms` | CLI `--help` / `platforms --json` | ✅ |
| `test_settings_and_tasks` | `settings list` / `task list` | ✅ |
| `test_doctor_offline_safe` | `doctor --json` 不崩 | ✅ |

最近一次运行：**10 tests, OK**（2026-12-20）。

## 2. 端到端（联网，实机）

| 场景 | 命令 | 结果 |
|---|---|---|
| B站解析 | `video resolve https://www.bilibili.com/video/BV1GJ411x7h7 --json` | ✅ 返回标题/作者/DASH 双轨 |
| 抖音下载（任务队列） | `video download <抖音链接> --out /tmp/yxdemo --limit 1` | ✅ 入队 1 / 成功 1，落盘 2,132,161 字节 |
| 任务查询 | `--json task list` | ✅ 状态 done、size 2,132,161 |
| 历史记录 | `--json history list` | ✅ 写入 1 条，标题/URL 正确 |
| 公告 | `--json announcement list` | ✅ 取到线上公告列表（含「云析电脑端维护调整通知」） |
| 设置 | `settings set max_concurrent_downloads 2` | ✅ 写入并回读 |
| 账号 | `account add quark --value … --primary` + `account list` | ✅ 主账号/备注/长度正确（**用的是假值，仅验证存储语义**） |
| 收藏 | `favorite add <抖音链接> --tags 学习,英语` | ✅ 平台识别 + 标签写入 |

| `task redownload` | 清文件/分片后重新排队 | ✅（离线：状态回 queued、分片被清） |
| 设置范围校验 | `settings set max_concurrent_downloads 99` | ✅ 拒绝（1–10） |
| 公告详情 | `announcement show <id>` | ✅ 取到正文（会让 viewCount+1） |

### v0.4.0 新增验证（2026-12-20 晚）

| 场景 | 命令 | 结果 |
|---|---|---|
| 只入队 | `video download --queue-only` | ✅ 任务 status=queued，未执行 |
| 运行中暂停 | `settings set download_speed_limit 51200` → `task run`（后台）→ 9s 后 `task pause 1` | ✅ 状态 running→paused，保留 `*.part0` 524,288 字节 |
| 断点续传 | `settings set download_speed_limit 0` → `task resume 1 && task run` | ✅ 1.6s 完成，最终 2,132,161 字节 |
| 后台 worker | `task worker status` | ✅ `{running:false,pid:0}`；start/stop 未做长跑回归 |
| 设置范围 | `settings set max_concurrent_downloads 99` | ✅ 拒绝（1–10） |
| 递归/验证命令 | `netdisk download --recursive`、`netdisk verify` | ⚠️ 无真实分享，仅验证参数与错误路径 |

### v0.5.0 新增验证（C1/C2）

| 场景 | 方式 | 结果 |
|---|---|---|
| C1 轮换取链 | 2 个账号 + 3 个文件，桩客户端记录每次用的凭据 | ✅ 序列 `c1,c2,c1` |
| C2 多源任务 | 2 个账号 + 1 个文件 | ✅ 任务 `extra.sources` 长度 2，取链各用一次 |
| 分片分流 | 10MB 虚拟文件、2 条源、4 并发（桩分片函数） | ✅ 两条源都被用到，合并后 10MB |
| 凭据覆盖 | `credential_override` 上下文 | ✅ 块内生效、块外恢复 |

## 3. 未执行 / 已知限制

- **网盘真实下载**：无账号与分享，未执行；10 个适配器均 `verified=False`。
- **磁力**：本机未安装 aria2c，只验证了「缺引擎时明确报错」。
- **C1/C2**：只用桩账号验证了分流逻辑，未用真实双账号跑过端到端。
- **DASH 合轨**：B站解析出双轨，未跑完整下载+合轨（避免拉大文件）。
- **小红书**：依赖 cookie；本次未跑视频笔记。
- **REPL**：只验证了 `--help` 与无子命令时的降级分支，未做交互回归。

## 4. 复测约定

- 每次改动 `cli.py` / `core/*` 必跑第 1 节；
- 改动引擎（`yunx_ai/*`）必跑第 1 节 + 第 2 节的抖音下载样例；
- 把结果贴到本文件对应行，写日期。