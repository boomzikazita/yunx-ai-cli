# yunx-ai

> 云析（[YunX](https://github.com/tidain/YunX-Desktop)）那套「粘贴链接就能解析/下载」的能力，做成**命令行 + MCP**：
> 视频 7 平台、网盘 10 家、磁力/BT、GitHub，纯 HTTP 为主，不烧第三方 API 额度。

**非官方项目。** 与 YunX 作者无隶属关系；实现是按行为重写，未复制其代码。详见 [DISCLAIMER.md](DISCLAIMER.md)。

## 仓库

- 源码：https://github.com/boomzikazita/yunx-ai-cli
- 发布：https://github.com/boomzikazita/yunx-ai-cli/releases/tag/v0.2.0
- 版本：v0.2.0（CI 在 Python 3.10 / 3.12 上跑语法检查 + 9 项单元测试 + 安装校验）

## 功能

| 类别 | 覆盖 | 说明 |
|---|---|---|
| 视频 | 抖音 / 小红书 / 哔哩哔哩 / 快手 / 微博 / AcFun / Pixiv | 抖音、小红书、B站、Pixiv 已实测；快手/微博/AcFun 按上游协议实现、待实测 |
| 网盘 | 夸克 / UC / 迅雷 / 百度 / 139 / 123 / 115 / 光鸭 / 蓝奏云 / 蓝奏云优享版 | 分享链接解析（列目录 + 取直链）；除夸克/UC 游客态外多数需要你自己的 cookie，**均未实测** |
| P2P | magnet / `.torrent` / ed2k | 调用本机已有的 aria2c（推荐）或 gopeed，不内嵌引擎 |
| GitHub | 仓库信息 / 文件直链 / Release 资产 / 分支归档 | 可用 `GITHUB_TOKEN` 提高限额 |
| 下载 | Range 分片并发 + 断点续传 / HLS / DASH 合轨 | DASH 合轨需要 ffmpeg（会自动找 Playwright 自带的那个） |
| MCP | `resolve` / `download` / `netdisk` / `github` / `magnet` / `probe` | 给 DSH、Claude Desktop 等直接调用 |

## 两种入口

| 入口 | 命令 | 说明 |
|---|---|---|
| 轻量 CLI + MCP | `yunx-ai` / `yunx-ai-mcp` | 本仓库 `yunx_ai/` 包，直接给 DSH 与脚本用 |
| CLI-Anything harness | `cli-anything-yunx` | `agent-harness/`，遵循 [CLI-Anything](https://github.com/HKUDS/CLI-Anything) 规范：命令组 + `--json` + REPL + 测试 |

```bash
# harness 安装（需先装根包）
uv venv .venv --python /usr/bin/python3
uv pip install --python .venv/bin/python -e . -e agent-harness
ln -sfn "$PWD/.venv/bin/cli-anything-yunx" ~/.local/bin/cli-anything-yunx
cli-anything-yunx --help
```

## 安装

```bash
git clone https://github.com/boomzikazita/yunx-ai-cli.git
cd yunx-ai-cli
pip install .            # 安装后可用 `yunx-ai` 命令
# 可选：小红书 cookie 刷新需要 playwright
pip install '.[cookie]' && playwright install chromium
```

要求：Python 3.10+，无第三方运行时依赖。

## 用法

### 视频

```bash
yunx-ai video "https://www.douyin.com/video/xxx" --summary      # 看解析结果
yunx-ai video "<链接>" --download --out ~/下载                  # 下载
yunx-ai video "<B站链接>" --download --video-only                # DASH 会自动合轨
```

### 网盘

```bash
yunx-ai netdisk "https://pan.quark.cn/s/xxxx" --list            # 列目录
yunx-ai netdisk "<分享链接>" --download --out ~/下载
```

凭据放 `~/.cache/yunx-ai/creds.json`（600），键为平台名，值是该平台的 cookie 字符串。
环境变量 `YUNX_AI_HOME` 可改数据目录。

### 磁力 / BT

```bash
sudo apt install aria2          # 一次性
yunx-ai magnet "magnet:?xt=urn:btih:..."
```

### GitHub

```bash
yunx-ai github "https://github.com/owner/repo" --download
yunx-ai github "https://github.com/owner/repo/releases/download/v1/x.zip" --download
```

### 自检与探针

```bash
yunx-ai doctor        # ttwid / cookie / ffmpeg / P2P 引擎 / 网盘模块
yunx-ai probe         # 抖音 + 小红书端到端
yunx-ai platforms     # 列出已注册平台
```

## MCP

```jsonc
// Claude Desktop / 任意 MCP 客户端
{
  "mcpServers": {
    "yunx": { "command": "yunx-ai-mcp", "args": [] }
  }
}
```

DSH 里注册（`cordis.patch.yml`）：

```yaml
- insert:
    - id: mcp-yunx
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: yunx
        transport: stdio
        command: /usr/bin/python3
        args: ["-m", "yunx_ai.mcp_server"]
        env: { PYTHONPATH: "/path/to/yunx-ai-cli" }
        toolCallTimeoutMs: 180000
```

## 已知限制

1. **抖音**能否解析取决于 `ttwid` 状态：新注册一般可用，被风控标记时分享页只剩 `byted_acrawler` 挑战页；代码已做「换一枚重试一次」。
2. **小红书**必须登录 cookie（未登录 302 到 `/login`）；`yunx-ai cookie-refresh` 可从浏览器 profile 导出，过期需重跑。
3. **B站**高清（1080P+）需要登录 cookie，匿名只能拿到低清档。
4. **网盘**各平台接口随时变化，且多数需要账号；未实测的模块保持 `verified = False`，见 README 表格。
5. 小红书去水印原图常见 **HEIF**，如需转码请自备 ffmpeg。
6. 不做评论、字幕/ASR、私密或付费内容。

## 致谢

- [tidain/YunX-Desktop](https://github.com/tidain/YunX-Desktop)：协议细节与踩坑结论的主要来源。
- [CYQawa/YunX](https://github.com/CYQawa/YunX)：云析 Android 版。
- [JoeanAmier/XHS-Downloader](https://github.com/JoeanAmier/XHS-Downloader)：小红书原图 CDN 换算思路。

## 许可

[AGPL-3.0](LICENSE)。
## 平台实测状态

| 平台 | 模块 | 实测 |
|---|---|---|
| 抖音 | `douyin.py` | ✅ 解析 + 下载（无水印） |
| 小红书 | `xhs.py` | ✅ 图文解析 + 去水印原图（视频待样本） |
| 哔哩哔哩 | `media/bilibili.py` | ✅ 解析（匿名档；DASH 合轨需 ffmpeg） |
| Pixiv | `media/pixiv.py` | ✅ 解析 |
| 快手 | `media/kuaishou.py` | ✅ 解析（图集型作品只能拿封面） |
| 微博 | `media/weibo.py` | ⚠️ 代码就绪，缺活样本未实测 |
| AcFun | `media/acfun.py` | ⚠️ 代码就绪，缺活样本未实测 |
| 夸克 / UC | `netdisk/quark.py`、`uc.py` | ⚠️ 未实测（游客态取链） |
| 迅雷 | `netdisk/xunlei.py` | ⚠️ 未实测：列目录也需 captcha_token |
| 百度 | `netdisk/baidu.py` | ⚠️ 未实测：直链需登录；转存取链需显式调用 |
| 139 / 123 / 115 / 光鸭 / 蓝奏 ×2 | `netdisk/*.py` | ⚠️ 未实测：按上游源码移植，接口与加密逐条对照 |

`verified = False` 的模块表示「按源码实现、没有跑通过真实分享」，使用时请以实际报错为准。
