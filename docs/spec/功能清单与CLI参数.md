# YunX-Desktop 功能清单与 CLI 参数规格

> **读取时机**：要把 YunX 桌面应用的非 GUI 能力 CLI 化（设计 `cli-anything-yunx` 命令组、字段、参数）时先读本文。
> **适用路径**：`07-本机运维/yunx-ai/**`

- **源仓库**：`tidain/YunX-Desktop`，`main` 分支，git tree sha `8ee549507fcc3982818b08609199420dfb52b4c5`（2026-12-20 取）。
- **取法**：`GET /repos/tidain/YunX-Desktop/git/trees/main?recursive=1` 拿全树（370 blob），再按需 `raw.githubusercontent.com` 逐文件取，**未 clone**。
- **覆盖**：`desktop/src/main/kotlin/com/yunx/app/` 下 `ui/screens`（52 屏）、`ui/viewmodel`（29 个 VM）、`ui/resolve`、`ui/clipboard`、`ui/MainScreen.kt`、`data/db`（6 文件）、`data/repository`（25 文件）、`data/prefs/SettingsRepository.kt`、`data/announcement`、`data/security`、`data/backup`、`data/bridge`、`util/Log*.kt`、`util/DiagnosticLog.kt`、`data/update/UpdateChecker.kt`。
- **未覆盖（本文不做结论）**：`ui/login/*`、`ui/jcef/*` 内嵌浏览器登录流程的具体实现；各平台 `data/network/*Api.kt` 的接口字段细节；`main.js` 之外的宿主壳。
- **引用约定**：下文 `文件:行号` 均指上述 sha 的原始文件；同名文件全路径前缀省略为 `…/app/`。标注「未确认」的条目是我没有读到直接证据的，**不要当事实用**。

---

## 1. 功能矩阵

列说明：**入口**＝用户看到的界面；**底层**＝真正干活的 ViewModel / Repository 函数；**输入**＝调用参数；**输出/副作用**＝可观测结果与写状态；**CLI**＝命令行能否等价替代（能则写替代方式，不能则写原因）。

### 1.1 解析（Tab「解析」）

| # | 能力 | 入口 | 底层函数 | 输入 | 输出/副作用 | CLI 等价 |
|---|---|---|---|---|---|---|
| F1 | 解析分享链接并列出根目录 | 解析页输入框 | `ResolveViewModel.startResolve(link, pwd)` `ResolveViewModel.kt:886` | 分享原文/链接、提取码 | 建 session → 列根目录；**写 `link_history`**（`ResolveViewModel.kt:961`） | 可。`resolve <link> --pwd` → 输出 `session{shareId,stoken,title}` + 文件列表 JSON |
| F2 | 中文口令转真实分享链接 | 同输入框（非 URL 文本） | 先 `XunleiKouling` 再 `StarSeaApi.resolveToShareLink` `ResolveViewModel.kt:904-916` | 原文口令 | 成功则把口令换成真实链接，后续同 F1 | 可。同一入口自动兜底，`--kouling` 显式指定 |
| F3 | 按目录下钻 | 文件列表点文件夹 | `ResolveViewModel.openFolder(file)` `:1597` | `ShareFile.fid` | 更新目录栈 + 列子目录 | 可。`ls <fid>` |
| F4 | 返回上级 / 面包屑跳级 / 回输入页 | 列表顶部返回、面包屑 | `goBack()` `:1630`、`navigateToLevel(level)` `:1724`、`navigateBack()` `:1654`、`backToInput()` `:1663` | level / 无 | 仅改会话内导航状态，不写库 | 部分。CLI 用 `--dir <path>` 无状态寻址，不需要栈 |
| F5 | 取单文件下载直链（免转存优先） | 文件行「下行」按钮 | `fetchDownloadLink(file)` `:1770` → `resolveShareLink` `:1756` | `ShareFile` | 返回 `DownloadLink{fid,filename,downloadUrl,size,isHls,guestCookie,cleanupDirFid}`；夸克失败自动回退转存 | 可。`link <fid>` → 直链 JSON；`cleanupDirFid` 必须回传（见 F6） |
| F6 | 取链后关弹窗＝清理云端临时目录 | 关掉取链弹窗 | `dismissDownloadDialog()` `:1842` | 无 | 若 `cleanupDirFid != null` 调 `repo.cleanupTempDir` | 可。`link --no-cleanup` 开关；默认取链成功后清理 |
| F7 | 游客（未登录）取链 | 未登录直接下载 | `getGuestShareDownloadLink` `ShareResolveRepository.kt:59`；白名单 `supportsGuestDownload()` `ResolveViewModel.kt:864` | 无凭证 | 夸克/UC/光鸭/蓝奏优享/蓝奏放行；`guestCookie` 必须带进下载请求 | 可。`login` 未配置时自动走游客；`--guest` 强制 |
| F8 | 多选（含全选） | 长按/勾选文件行 | `enterMultiSelect` `:423`、`toggleSelect` `:429`、`toggleSelectAll` `:433`、`exitMultiSelect` `:441` | fid | 纯 UI 状态 | 不需要。CLI 用 fid 列表直接表达 |
| F9 | 批量下载（文件夹递归、保持目录结构） | 多选栏「下载」/「下载到…」 | `batchDownload(saveDir)` `:531` | 选中 fid 集合、可选保存目录 | 逐个取链入队；文件夹递归收集（相对路径＝文件夹名/子/…）；结束切下载页 | 可。`download <fid...> [--dir]`；递归逻辑必须复刻（`collectShareFolder`） |
| F10 | 单文件下载入队 | 取链弹窗「开始下载」 | `startDownload(link)` `:2028` → `enqueueDownload` `:1863` | `DownloadLink`、凭证、文件名、保存目录 | 写 `download_task`；带平台凭证/UA；夸克做 CDN 优选 | 可。`download --url <直链> --header ...` 或 `download <fid>` |
| F11 | 转存到网盘指定目录 | 文件行「转存」→ 目录选择 | `requestSave(file)` `:229` → `saveToCloud(toDirFid)` `:249` | `ShareFile`、目标目录 fid | 分平台写网盘；游客直接拒绝 | 可。`save <fid> --to-dir <fid>`；需先 `ls --cloud` 拿目标目录 fid |
| F12 | 批量转存到根目录 | 多选栏「转存」 | `batchSaveToCloud()` `:447` | 选中集合 | 先整批查一次空间配额（`ensureBatchSpace`），逐项转存；可中断 | 可。`save --all --to-dir <root>`；输出 `{ok, fail[], reason}` |
| F13 | 收藏当前分享 | 详情页书签图标 | `addCurrentToBookmark(title, category)` `:1683` | 标题（空＝分享标题）、分类 | 写 `bookmark` | 可。`favorite add --from-current --category` |
| F14 | 解析历史查看/单删/清空 | 详情页「解析历史」 | `linkHistoryFlow()` `:1708`、`deleteLinkHistory(id)` `:1711`、`clearLinkHistory()` `:1716`；弹窗 `ui/resolve/LinkHistoryDialog.kt` | id | 读/写 `link_history` | 可。`history list\|rm\|clear` |
| F15 | 百度 >300MB 限速提示 | 百度分享取链前 | `ShareDetailScreen.kt:157` `checkBaiduLimit` | 文件大小 | **只读**提醒，可勾选不再提示 → 写 `baidu_limit_hint_dismissed` | 半可。CLI 可输出 `warning` 字段，不阻塞 |
| F16 | 打开已保存文件/所在目录 | 下载卡片、详情 | `openFolder` `:1597` 不涉及；`DesktopActions.openFile/revealFile` | 绝对路径 | 调系统 shell，**纯 GUI** | 不可替代也不需要（`xdg-open` 自行处理） |
| F17 | 从执行页一键跳转下载页 | 解析页/网盘页入队后 | `downloadStarted` 标志 | — | 切 Tab | 不需要 |

### 1.2 GitHub 解析（同一入口，独立链路）

| # | 能力 | 入口 | 底层函数 | 输入 | 输出/副作用 | CLI 等价 |
|---|---|---|---|---|---|---|
| F18 | 识别 GitHub 链接类型 | 解析输入框 | `GitHubLinkParser.parse(text)` `GitHubLinkParser.kt:66` | 文本 | 四类：`Repository{owner,repo,subPath}` / `Account{owner}` / `DirectFile{url,fileName}`；支持 raw、releases/download、/raw/、仓库、账号主页 | 可。`resolve` 内部先跑此判别 |
| F19 | 浏览仓库/账号（文件树、README、Release、徽章） | 解析页 | `startGitHubResolve(linkType)` `:1090`、`refreshGitHubCurrentNode()` `:1041`、`loadGitHubDir` | owner/repo/ref | 匿名 60 次/小时，配 Token 后 5000（`GitHubTokenStore.kt:11`） | 可。`gh ls <owner>/<repo>[/path]`；建议复用 GitHub Token |
| F20 | GitHub 文件直链下载（镜像 + 回退） | 文件行下载 | `batchGitHubDownload(saveDir)` `:1496`、`githubUrlForFid` `:1469` | fid、镜像前缀 | 直链＝`raw.githubusercontent.com/...`，前缀由 `GitHubMirror.activePrefix()` 定 | 可。`download --github`；镜像前缀可 `--mirror` 覆盖 |
| F21 | 记录 GitHub 解析历史 | 同上 | `recordLinkHistory(repo.fullName)` `:1120`、`recordLinkHistory(linkType.owner)` `:1129` | 全名/owner | 写 `link_history`（platform=GITHUB） | 可，同 F14 |

### 1.3 视频解析

| # | 能力 | 入口 | 底层函数 | 输入 | 输出/副作用 | CLI 等价 |
|---|---|---|---|---|---|---|
| F22 | 视频链接解析（7 平台） | 解析页识别到视频域名后切视频页 | `VideoResolveViewModel.resolve(text, qualityQn)` `VideoResolveViewModel.kt:53` → `VideoParseRepository.parse` `VideoParseRepository.kt:30/41` | 文本、清晰度 qn（可空） | 返回 `VideoParseResult{platform,title,author,cover,text,timestampSeconds,url,medias[],notice,qualities[],selectedQn}`；**不落库** | 可。`video resolve <url> [--qn 80]` 输出同结构 JSON |
| F23 | 短链展开 | 同上 | `expandShortLink` `VideoParseRepository.kt:62` | 短链 | 最多 5 跳；抖音/快手用 iPhone UA | 可，属内部步骤 |
| F24 | 切换清晰度重解析（仅 B 站） | 结果页清晰度条 | `selectQuality(qn)` `VideoResolveViewModel.kt:77` | qn | 用同链接以新 qn 重解析 | 可。`video resolve --qn` |
| F25 | 视频/图片在线预览 | 结果页「预览」 | `VideoResultSection.kt:527` → JavaFX/ffplay（`FfplayManager`） | 媒体 URL + headers | **纯 GUI**（需播放器窗口） | 不可替代。CLI 输出 `url/headers/previewUrl`，交外部播放器 |
| F26 | 下载媒体（DASH 合轨 / 动图 / HLS） | 结果页「下载」「下载所选」 | `enqueueVideoMedias(...)` `MainScreen.kt:1695` → `DownloadManager.enqueue` | `VideoMedia`（url/audioUrl/motionUrl/isHls/headers） | 写 `download_task`；B 站高清走双轨下载后合轨 | 可。`video download <url> --all\|--index 1,2` |
| F27 | 浏览器插件静默解析 | 插件（不经界面） | `parseForPlugin(bvid, qn)` `VideoResolveViewModel.kt:95`、`parseForPluginUrl(url)` `:102` | BVID / 页面 URL | 直接返回解析结果供入队 | 可。`video resolve --bvid` 或 `--url` |

### 1.4 网盘（Tab「网盘」，10 个平台）

10 个平台：夸克、UC、迅雷、百度、139、123、115、光鸭、蓝奏优享、蓝奏（`ShareLinkParser.kt:4` 的 `SharePlatform` 再加 GITHUB）。每个平台一套 `*CloudViewModel` + `*CloudScreen`，**函数签名同构**，下表以夸克的 `QuarkCloudViewModel.kt` 与 115 的 `Pan115CloudViewModel.kt` 为代表，其余平台见「同构」备注。

| # | 能力 | 入口 | 底层函数 | 输入 | 输出/副作用 | CLI 等价 |
|---|---|---|---|---|---|---|
| F28 | 浏览个人网盘目录 | 网盘页 → 平台 | `loadRoot()` `QuarkCloudViewModel.kt:154`、`openFolder` `:161`、`back` `:168`、`navigateToLevel` `:179` | fid | 只读 | 可。`cloud ls <platform> [--dir <fid>]` |
| F29 | 空间配额（9 平台并发查） | 网盘页顶部「空间总览」 | `DriveQuotaViewModel`（`quarkQuota` … `ilanzouQuota`，`DriveQuotaViewModel.kt:54-79`） | 各平台凭证 | 只读 `QuotaInfo{used,total,usedInTrash}` | 可。`cloud quota [--platform]` |
| F30 | 单文件下载 / 文件夹递归下载 | 文件行下载 | `downloadFile()` `:334`、`downloadFileTo(dir)` `:337`、`downloadFolder(saveDir)` `:266` | fid、保存目录 | 写 `download_task`；`cleanupDirFid` 完成后清理 | 可。`cloud download <fid...> [--dir]` |
| F31 | 批量下载 | 多选栏 | `downloadSelected(saveDir)` `:544` | 选中集合 | 同上，可中断（`cancelDownload()` `:69`） | 可 |
| F32 | 重命名 | 更多 → 重命名 | `renameFile(newName)` `:410` | fid、新名 | 改云端，随后刷新当前目录 | 可。**写操作**，建议默认需 `--yes` |
| F33 | 新建文件夹 | 标题栏「新建文件夹」 | `createFolder(name)` `:436` | 名称 | 改云端 | 可（写） |
| F34 | 移动文件 | 更多 → 移动 | `moveFile(toDirFid)` `:460`、`moveSelected` `:646` | 目标目录 fid | 改云端 | 可（写） |
| F35 | 删除（进回收站） | 更多 → 删除 | `deleteFile()` `:486`、`deleteSelected` `:673` | fid | 改云端；UI 提示「删除后将移入回收站」 | 可（写），建议默认拒绝、需 `--force` |
| F36 | 创建分享并取链接+提取码 | 更多 → 分享 | `shareFile(urlType, passcode, expiredType)` `:510`、`shareSelected` `:614` | `urlType`（有码=2/无码=1，`CloudFileSheets.kt:545`）、4 位 `passcode`、`expiredType` | 返回 `ShareInfo{shareUrl,passcode,pwdId,title,expiredType,warning}` | 可。`cloud share --fid --passcode --expire`；`expiredType` 用中性码 1/2/3/4 见 §7.4 |
| F37 | 115 分享（参数更窄） | 同上 | `Pan115CloudViewModel.shareFile(expiredType)` `:462` | 只有有效期 | `ShareExpire.pan115Duration` 映射到 "-1"/"1"/"3"/"5"/"7"/"15" | 可，CLI 需按平台分参 |
| F38 | 目录刷新 | 下拉刷新 | `refresh()` `:702` 等 | — | 只读 | 可 |
| F39 | 平台登录（网页登录，内嵌 Chromium） | 网盘页/账号弹窗 | `*LoginScreen` + `JcefLoginPane` | 扫码/页面登录 | 写对应账号表（cookie/accessToken 加密） | **不可等价**。CLI 只能：`account import`（备份 JSON）、`account set --platform --cookie-file` 直填凭证；扫码登录本质是 GUI |
| F40 | 迅雷账号密码 + 短信登录 | 迅雷登录页 | `XunleiAccountViewModel.login(username, password)` `:94` → `loginWithPassword`；短信步 `smsSent` `:47` | 用户名/密码/验证码 | 写 `xunlei_account`（含 `authType`、`deviceId`、`captchaToken`） | 半可。密码登录可脚本化，短信验证码需交互；建议只做 `account import` |
| F41 | 多账号管理（列表/设主/改备注/退出） | 账号管理页 | `MultiAccountViewModel`（`accountsOf` `:32`、`setPrimary` `:41`、`rename` `:45`、`remove` `:67`）→ `AccountDirectory` | platform、id、remark | 写账号表；删除主账号自动补位；末个账号被删时清 JCEF Cookie | 可。`account list\|primary\|remark\|rm`，详见 §6 |
| F42 | 添加账号（先清登录态） | 账号弹窗「添加账号」 | `prepareAddAccount(platform)` `MultiAccountViewModel.kt:57` | platform | 清内嵌浏览器 Cookie，再开登录页 | **不可等价**（清 Cookie 是 GUI 前置），CLI 用 import |
| F43 | 视频平台账号（网页/手动 Cookie） | 网盘页「视频解析」区 | `VideoAccountViewModel` / `VideoAccountRepository.save(platform, cookie, newAccount)` `VideoAccountRepository.kt:50` | platform、完整 Cookie | **先 `validateCookie` 网络校验再落库**，写 `video_account`（加密） | 可。`account set --kind video --platform BILIBILI --cookie-file`，必须走校验 |

### 1.5 下载（Tab「下载」）

| # | 能力 | 入口 | 底层函数 | 输入 | 输出/副作用 | CLI 等价 |
|---|---|---|---|---|---|---|
| F44 | 任务列表 + 实时速度/进度 | 下载页 | `DownloadViewModel.tasks/stats` `DownloadViewModel.kt:35/43` | — | 读 `download_task` + 内存 `DownloadStats` | 可。`task list [--status]`，速度字段仅同进程有效 |
| F45 | 手动添加下载任务 | 下载页「＋」 | `DownloadScreen.kt:1327` `AddDownloadDialog` → `DownloadViewModel.enqueue(url,fileName,headers,platform,saveDir)` `:46` | url（HTTP/磁力/ed2k/.torrent 绝对路径）、显示名、保存目录 | 写 `download_task`；P2P 只有 Gopeed 引擎能下 | 可。`task add <url> [--name] [--dir] [--header]` |
| F46 | 暂停/继续/删除/重新下载/全部暂停/全部开始/删已完成/删全部 | 任务卡与批量栏 | `pause(id)` `:59`、`resume(id)` `:61`、`remove(id,deleteLocal)` `:63`、`redownload(task)` `:66`、`pauseAll` `:74`、`resumeAll` `:82`、`removeAll` `:90`、`removeCompleted` `:95` | 任务 id、是否删本地文件 | 写 `download_task`；`deleteLocal=true` 会**删磁盘文件** | 可。`task pause\|resume\|rm [--delete-file]`；删文件默认关闭 |
| F47 | 下载完成后关机 | 下载页开关 / 根部倒计时弹窗 | `setShutdownWhenDone` `:155`、`startShutdownCountdown` `:181`、`shutdownNow()` `:176` | 布尔 | 写 `shutdown_when_downloads_complete`；倒计时 60s；真关机 `DesktopActions.shutdownComputer(0)` | 可但危险。建议 CLI 只做 `task wait --then shutdown` 显式动作 |
| F48 | 下载调试（分片快照/事件流/强制重连） | 任务右键「调试信息」 | `chunkDebugSnapshot` `:200`、`resourceDebugSnapshot` `:203`、`debugLogEntries` `:206`、`forcePreemptChunk` `:209` | 任务 id | 读内存 + `DownloadDebugLog`；需先开 `download_debug` | 可（只读为主）。`task debug <id>` |
| F49 | 引擎管理（Gopeed 内核导入/更换/删除、DHT、Tracker） | 设置 → 引擎管理 | `DownloadEngineScreen.kt`（`:410` 下载内核、`:420` 导入本地内核、`:496` DHT、`:526` Tracker） | zip/exe 文件、布尔 | 落缓存目录 + 写 `download_engine`/`bt_dht_enabled`/`bt_trackers` | 半可。配置可 CLI 读写；内核下载/导入可脚本化，属安装动作 |
| F50 | 浏览器插件桥（本地 HTTP） | 浏览器扩展（无界面） | `BrowserBridgeServer` 端口 `37021–37030`，`/ping` `/hook` `/bili` `/video`（`BrowserBridgeServer.kt:30-31, 103,122,182,235`） | `/hook`：`{url,fileName,fileSize,pageUrl,referer,userAgent,cookie,mime,rootDomain}`；`/bili`：`{bvid,pageUrl,qn,mode,title}`；`/video`：`{platform,url,title,pageUrl}` | `/hook` **挂起等用户弹窗决定**（超时 120s 归还浏览器）；`/bili` `/video` 静默入队 | 不可等价（需 GUI 确认），但可用 `/bili` `/video` 语义做 `--yes` 自动入队 |
| F51 | 下载线程/限速/并发/重试 | 设置 → 下载 | `SettingsRepository` 见 §3 | 见 §3 | 写 pref，新任务生效 | 可 |

### 1.6 设置（Tab「设置」）

| # | 能力 | 入口 | 底层 | 输入 | 输出/副作用 | CLI 等价 |
|---|---|---|---|---|---|---|
| F52 | 全部设置读写 | 设置页 + 5 个二级页 | `SettingsRepository`（`java.util.prefs` 节点 `yunx/settings`，`AppContext.kt:42`） | 见 §3 | 写 prefs | **完全可替代**（§3 已列全部键） |
| F53 | 储存目录（数据库/缓存/下载目录、加密等级、搬迁） | 设置 → 储存目录 | `StorageDirectoryScreen.kt`（`:585` 搬迁、`:623` 切档、`:598` 清缓存）；`SettingsRepository.storageDbDir/storageCacheDir/dbEncryptionLevel` | 绝对路径、档位 id | 写 prefs；搬迁是**文件级移动**，需重启 | 可（读）/ 慎（写）。CLI 建议只读 + 单键写，搬迁不建议暴露 |
| F54 | 认证备份导出/导入 | 设置 → 认证备份 | `AuthBackupManager.export(password, onlyLoggedIn)` `AuthBackupManager.kt:74`、`import(content,password)` `:228`、`defaultBackupFileName` `:416` | 口令 ≥8 位、范围（仅已登录/全部） | **AES-GCM 加密**的 `yunx_auth_backup` v1 JSON；导入=批量写账号表 | 可。`account export --password --scope`、`account import --file --password` |
| F55 | 检查更新 / 忽略版本 / 预发布 | 设置「检查更新」、启动检查 | `UpdateChecker.fetchLatestRelease(includePrerelease)` `UpdateChecker.kt:192`；忽略写 `miscPrefs["ignored_version"]` `MainScreen.kt:880` | 是否含预发布 | 读 GitHub `releases/latest`；镜像前缀 `cdn.gh-proxy.org`（`UpdateChecker.kt:29`） | 可。`update check [--prerelease]`，输出 tag/assets/mandatory |
| F56 | GitHub Token 配置 | 网盘页入口弹窗 | `GitHubTokenStore.setToken/getToken`（`miscPrefs["github_token_encrypted"]`，AES-GCM） | PAT | 只提升 API 限额（60→5000/h） | 可。`settings set github_token`（加密落盘） |
| F57 | 主题/外观/窗口位置/图标 | 设置 → 主题与外观 | `ThemeController`、`SettingsRepository` | 见 §3 | 写 prefs | 只读可（`settings get --all`），写无意义 |
| F58 | 开发调试（诊断模式/下载调试/全量 SHA-256） | 设置「关于」长按 | `SettingsRepository.diagnosticMode/downloadDebug/fullFileSha256`；关下载调试会**清空日志**（`SettingsScreen.kt:778`） | 布尔 | 写 prefs；开诊断=开始写 `diagnostic_logs/` | 可。`settings set diagnostic_mode true` |

### 1.7 公告 / 日志 / 壳

| # | 能力 | 入口 | 底层 | 输入 | 输出/副作用 | CLI 等价 |
|---|---|---|---|---|---|---|
| F59 | 公告列表（分页 100/页） | 标题栏铃铛 → 公告页 | `AnnouncementApi.fetchPage(page,pageSize)` `AnnouncementApi.kt:103`；`AnnouncementViewModel.loadFirstPage/loadMore` `:153/181` | page、pageSize | **GET 有副作用**：每次成功调用计入服务端「客户端启动数」，禁止轮询（`AnnouncementApi.kt:21`） | 可。`announcement list [--page N]`，并在文档标注副作用 |
| F60 | 公告详情（正文 Markdown/HTML） | 点条目 | `AnnouncementApi.fetchDetail(id)` `:119`；`openDetail(id)` `AnnouncementViewModel.kt:211` | id | **详情让 `viewCount +1`**；按 id 缓存 | 可。`announcement show <id>`，输出 `content` |
| F61 | 未读角标 / 已读标记 / 全部已读 | 铃铛角标、公告页 | `AnnouncementReadStore`（prefs 节点 `yunx/announcement`，键 `read_ids`，**最多 500 条** `AnnouncementReadStore.kt:96`）；`markAllRead()` `AnnouncementViewModel.kt:265` | id 列表 | 只写本地 prefs；服务端无已读接口 | 可。`announcement read <id>` / `mark-all-read` |
| F62 | 启动公告弹窗 | 启动时 | `checkStartup()` `AnnouncementViewModel.kt:86`、`pickPopupCandidate` `:277` | — | 优先未读置顶，否则最新未读；「知道了」也算已读 | **GUI 专属**（弹窗）。CLI 用 `announcement list --unread` 表达 |
| F63 | 运行日志导出 | 设置 → 日志 | `LogExporter.export()`（→ `<cache>/logs/yunx_log_<ts>.txt`）、`saveToDownloads()`、`clearLog()`、`exportDiagnosticZip()` `LogExporter.kt:20/44/62/75` | — | 读 `<dataDir>/files/yunx-desktop.log`；清空会截断 + 删 `.1.log` | 可。`log export [--out]`、`log clear`（危险，默认拒绝） |
| F64 | 诊断日志 zip | 设置 → 日志/开发调试 | `DiagnosticLog.exportZip()` `DiagnosticLog.kt:274` | — | 打包 6 模块日志 + 主日志 + jcef.log + JVM 崩溃件 + `environment.txt` → `<cache>/logs/yunx_diagnostic_logs_<ts>.zip` | 可。`log export --diagnostic` |
| F65 | 剪贴板检测（页内提示） | 解析页输入态 | `ResolveScreen.kt:162` `maybeSuggestClipboard`，2s 轮询 `:194` | 剪贴板文本 | 纯 UI | 不可替代（无剪贴板语义）。等价：`resolve "$(xclip -o)"` |
| F66 | 后台剪贴板弹窗 | 主窗失焦时右下角 | `ClipboardLinkDetector` `ClipboardLinkPopup.kt:128`（1s 轮询；需失焦且是受支持链接；10s 自动消失 `:224`） | 剪贴板 | 纯 GUI | **GUI 专属**。CLI 不需要常驻弹窗 |
| F67 | 首启引导 | 首次启动 | `showOnboarding = !miscPrefs.getBoolean("onboarding_shown")` `MainScreen.kt:257` | — | 写 `onboarding_shown` | 只读可 |
| F68 | 单实例 / 托盘 / 关窗行为 | 壳层 | `SingleInstance`、`TrayManager`、`closeBehavior`（ask/exit/tray） | — | 写 `close_behavior` | 不需要（CLI 无常驻窗口） |

**小计：68 条能力**（F1–F68）。

---

## 2. 持久化模型

### 2.1 位置与格式

| 项 | 值 | 证据 |
|---|---|---|
| 数据根 | `~/.yunx-desktop`（可用环境变量 `YUNX_DESKTOP_DATA_DIR` 覆盖） | `AppContext.kt:24-25` |
| 数据库目录 | 默认＝数据根；放 `yunx.db` + `credential.key`（**两者必须同目录**） | `AppContext.kt:15,52` |
| 缓存根 | 默认 `<数据根>/cache`：下载分片、合并临时文件、JCEF 数据 | `AppContext.kt:56` |
| 日志 | `<数据根>/files/yunx-desktop.log`（周轮转，只留 `.1.log`） | `Log.kt:21-27` |
| 诊断日志 | `<数据根>/diagnostic_logs/<module>.log`（6 模块、单文件 2MB、每模块 5 个、总量 10MB） | `DiagnosticLog.kt:37-61, 52` |
| 设置 | `java.util.prefs` 节点 `yunx/settings`（Linux 实际落 `~/.java/.userPrefs/yunx/settings/prefs.xml`） | `AppContext.kt:42` |
| 杂项 | 节点 `yunx/misc`：`onboarding_shown`、`ignored_version`、`github_token_encrypted` | `AppContext.kt:32-33` |
| 公告已读 | 节点 `yunx/announcement`，键 `read_ids`（JSON 数组，最多 500） | `AnnouncementReadStore.kt:28,96` |
| 迅雷指纹 | 节点 `yunx/xunlei_fp` | `AppContext.kt:45` |
| 数据库 schema | Room v13 的最终形态；JDBC 直连 SQLite，无历史迁移 | `AppDatabase.kt:22,88` |

> **注意**：`storage_db_dir` / `storage_cache_dir` 存在 **prefs**（不在数据库目录里），否则搬走数据目录后找不到数据（`SettingsRepository.kt:157-172`）。

### 2.2 表清单（18 张）

10 张账号表：`quark_account`、`uc_account`、`xunlei_account`、`baidu_account`、`c139_account`、`pan123_account`、`pan115_account`、`guangya_account`、`ilanzou_account`、`lanzou_account`（`AppDatabase.kt:266-275`）；`video_account`（`:276`）；`download_task`（`:277`）；`bookmark`（`:278`）；`link_history`（`:279`）。

### 2.3 `download_task`（`Entities.kt:136-207`）

| 字段 | 类型 | 说明 | 加密 |
|---|---|---|---|
| `id` | Long 自增 | 主键 | 否 |
| `url` | String | 直链/磁力/ed2k/种子路径 | 否 |
| `fileName` | String | 落盘名 | 否 |
| `totalSize` / `downloadedSize` | Long | 进度 | 否 |
| `status` | Int | 0 等待 / 1 下载中 / 2 暂停 / 3 完成 / 4 失败（`Entities.kt:192-196`） | 否 |
| `errorMsg` | String | 失败原因 | 否 |
| `savePath` | String | 完成后的绝对路径 | 否 |
| `requestHeadersJson` | String | Cookie/Referer/UA | **是** |
| `chunkCount` / `plannedTotalSize` | Int/Long | 首次探测后固定的分片方案 | 否 |
| `cleanupId` | String | 完成后要删的云端临时目录（当前夸克） | 否 |
| `platform` | String | 来源平台（`DownloadPlatform` 常量） | 否 |
| `shareUrl` | String | 原始分享链接（右键复制用） | 否 |
| `avgSpeed` | Long | 完成时平均速度 | 否 |
| `engineTaskId` | String | 外部引擎（Gopeed）任务 ID；空＝内置下载器 | 否 |
| `altSourcesJson` | String | C2 多源备选直链 JSON | **是**（`download.altSources`） |
| `saveDir` | String | 任务级保存目录覆盖 | 否 |
| `directPart` / `directMode` | String/Int | 直写临时文件与模式（0/1/2） | 否 |
| `mergeAudioUrl` | String | DASH 音轨地址 | 否 |
| `mergeAudioHeadersJson` | String | 音轨请求头 | **是**（`download.mergeAudioHeaders`） |
| `motionUrl` | String | 动图资源（Motion Photo 合成） | 否 |
| `threads` | Int | 任务级线程数覆盖（0＝跟随平台设置） | 否 |
| `createTime` | Long | 建任务时间 | 否 |

### 2.4 `bookmark`（`Entities.kt:210-232`）

`id`、`link`（完整链接/分享文案原文）、`title`（可空，空则回退显示 link）、`platform`（平台枚举名，如 `QUARK`，未知空串）、`pwd`（提取码，可空）、`category`（默认 `未分类`）、`createTime`。**无加密字段**。

### 2.5 `link_history`（`Entities.kt:235-246`）

`id`、`url`（完整分享链接）、`title`（解析后回填，空则回退 url）、`platform`、`pwd`、`createTime`。**无加密字段**。

### 2.6 账号表通用字段（`MultiAccountEntity.kt:10-28`）

| 字段 | 说明 |
|---|---|
| `id` | 主键。老数据＝平台常量（`"quark"`），新增账号＝`<platform>-<时间戳36进制>`（`newAccountId` `:31`） |
| `nickname` | 平台侧昵称（可空） |
| `remark` | 用户备注，空＝回退显示 nickname |
| `isPrimary` | 主账号标记；同平台**只应**一条为 true |
| `updatedAt` | 更新时间 |

平台专有凭证字段与加密 purpose（`SecureAccountDaos.kt:211-390`）：

| 平台 | 凭证字段 | 加密 purpose |
|---|---|---|
| 夸克 / UC / 百度 / 115 / 蓝奏 | `cookie` | `quark.cookie` / `uc.cookie` / `baidu.cookie` / `pan115.cookie` / `lanzou.cookie` |
| 139 | `cookie`、`authorization` | `c139.cookie`、`c139.authorization` |
| 123 | `accessToken`、`account` | `pan123.accessToken`（`account` 明文） |
| 迅雷 | `accessToken`、`refreshToken`、`deviceId`、`captchaToken`、`authType` | `xunlei.*` 四项（`authType` 明文） |
| 光鸭 | `accessToken`、`refreshToken`、`deviceId`、`deviceSign`、`account` | `guangya.*` 四项 |
| 蓝奏优享 | `appToken`、`password`、`uuid`、`account`、`userId` | `ilanzou.appToken`、`ilanzou.password` |
| 视频（一张表） | `platform`、`cookie` | `video.cookie` |

### 2.7 加密机制

- 算法：**AES-256-GCM**，12 字节随机 IV，AAD＝purpose 字符串；密文格式 `yunx:v1:<ivB64>:<ctB64>`（`CredentialCipher.kt:67-105`）。
- 主密钥：首次启动随机 32 字节 → `<数据库目录>/credential.key`。
- 密钥包裹档位（`DbKeyStore.kt:20-38`）：`loose`＝明文裸密钥；`normal`（默认）＝PBKDF2(机器指纹, salt) 包裹，格式 `yunx:key:mk:v1:...`；`strict`＝Windows DPAPI（`yunx:key:dpapi:v1:...`）；`strictest`＝SQLCipher 整库加密，**尚未支持**。
- 换机/换用户后 `normal`/`strict` 档解不开 → 凭证全部要重登；密钥解不开时**不删原值**（`CredentialCipher.kt:40-61`、`GitHubTokenStore.kt:30-32`）。
- **只加密凭证列**：任务文件名/URL/保存路径、收藏、历史、备注、昵称都是明文（`DbKeyStore.kt:33-34` 明说）。

### 2.8 DAO 方法面（CLI 可直接映射）

- 账号（10 套同构）：`observeAccount/observeAccounts/getAccount/getAccounts/upsert/setPrimary(id)/updateRemark(id,remark)/deleteById(id)/clear`（`Daos.kt:9-127`）。
- 视频账号：多 `getActive(platform)`、`countOf(platform)`、`setPrimary(platform,id)`、`clearPlatform(platform)`（`Daos.kt:133-144`）。
- 下载任务：`insert/get/listAll/updateProgress/updatePlan/updateRequestHeaders/updateStatus/updateError/complete/delete/updateEngineTaskId/updateDirect/updateFileName/listSyncableEngineTasks/repairCompletedProgress/markInterruptedAsPaused`（`Daos.kt:146-170`）。
- 收藏：`observeAll/observeCategories/insert/updateCategory/delete`（`Daos.kt:172-178`）。
- 历史：`observeAll/search(query)/insert/delete/clear`（`Daos.kt:180-186`）。

---

## 3. 设置项清单

全部来自 `data/prefs/SettingsRepository.kt`，键名与上游一致（`SettingsRepository.kt:8` 类注释）。存储＝prefs 节点 `yunx/settings`。

### 3.1 下载

| 键 | 类型 | 默认 | 范围/取值 | 证据 |
|---|---|---|---|---|
| `download_threads` / `download_threads_<platform>` | Int | 32 | 1–512；迅雷固定 8 不可改 | `:20-34`、`:643-646` |
| `download_dir_uri` | String? | null（＝系统「下载」目录） | 绝对路径；空＝移除 | `:37-41` |
| `browser_hook_last_save_dir` | String | `""` | 绝对路径；空＝跟随全局 | `:44-50` |
| `max_concurrent_downloads` | Int | 3 | 1–10 | `:59-63` |
| `download_speed_limit` | Long | 0（不限） | ≥0，字节/秒 | `:66-70` |
| `download_retry_count` | Int | 3 | 0–10 | `:73-77` |
| `keep_awake_downloading`（旧键 `keep_download_when_locked`） | Boolean | true | — | `:80-85` |
| `shutdown_when_downloads_complete` | Boolean | false | — | `:92-96` |
| `notification_show_speed` | Boolean | true | — | `:99-103` |
| `quark_no_save_download` | Boolean | true（免转存） | — | `:106-110` |
| `clipboard_link_detection` | Boolean | true | — | `:113-117` |
| `accept_prerelease_update` | Boolean | false | — | `:120-124` |

### 3.2 调试与储存

| 键 | 类型 | 默认 | 取值 | 证据 |
|---|---|---|---|---|
| `diagnostic_mode` | Boolean | false | — | `:131-135` |
| `download_debug` | Boolean | false | 关闭会**清空下载调试日志** | `:141-146` |
| `download_full_sha256` | Boolean | false | 关下载调试时会被一并关闭 | `:151-156` |
| `storage_db_dir` | String? | null（＝数据根） | 绝对路径；**改动需重启** | `:162-166` |
| `storage_cache_dir` | String? | null（＝`<数据根>/cache`） | 绝对路径 | `:169-173` |
| `db_encryption_level` | String | `normal` | `loose`/`normal`/`strict`/`strictest`（最后一项未支持） | `:179-183` |

### 3.3 窗口与外观

| 键 | 类型 | 默认 | 取值 | 证据 |
|---|---|---|---|---|
| `close_behavior` | String | `ask` | `ask`/`exit`/`tray` | `:191-195`、`:578-582` |
| `window_startup_position` | String | `last` | `last`/`topLeft`/`bottomLeft`/`center`/`topRight`/`bottomRight`/`custom`；非法回退 `last` | `:202-206`、`:570-597` |
| `window_last_position` | String? | null | 内部记录 | `:209-214` |
| `window_custom_position` | String? | null | 内部记录 | `:217-222` |
| `app_icon_variant` | Int | 0 | 0–1 | `:225-229` |
| `ignore_ssl_cert` | Boolean | false | 危险，仅调试 | `:232-236` |
| `baidu_limit_hint_dismissed` | Boolean | false | 「百度 >300MB 不再提示」 | `:239-243` |
| `dark_mode` | Int | 0 | 0–2 | `:246-250` |
| `theme_color_mode` | Int | 0 | 0–2 | `:253-257` |
| `reduce_motion` | Boolean | false | — | `:263-267` |
| `theme_seed_color` | Long | `0xFF415F91` | 任意 ARGB | `:270-274`、`:686` |
| `home_shortcut_enabled` | Boolean | false | 开启后主页显示收藏快捷方式 | `:416-420` |

### 3.4 网络与更新

| 键 | 类型 | 默认 | 取值 | 证据 |
|---|---|---|---|---|
| `github_mirror_prefix` | String? | null（＝自动实测最快） | URL 前缀 | `:280-284` |
| `github_mirror_fastest` | String? | null | 内部缓存 | `:287-291` |
| `github_mirror_probed_at` | Long | 0 | 上次探测时间 | `:294-298` |
| `proxy_mode` | String | `direct` | `direct`/`system`/`manual`；非法回退 direct | `:305-316`、`:600-604` |
| `proxy_enabled` | Boolean | false | 旧键，已由 `proxy_mode` 取代（迁移用 `:307-311`） | `:319-323` |
| `proxy_host` | String | `""` | 主机名/IP | `:326-330` |
| `proxy_port` | Int | 7890 | 1–65535 | `:333-337`、`:648` |

### 3.5 实验性（设置 → 实验性功能）

| 键 | 类型 | 默认 | 取值 | 证据 |
|---|---|---|---|---|
| `http2_enabled` | Boolean | false | — | `:343-347` |
| `download_buffer_size` | Int | 65536（64KB） | 16KB–4MB；UI 档位 16/32/64/128/256KB | `:353-362`、`:663-668` |
| `slow_preempt_enabled` | Boolean | true | — | `:365-369` |
| `slow_preempt_min_bps` | Long | 12288（12KB/s） | 4KB–10MB/s | `:372-380`、`:671-677` |
| `slow_preempt_min_age_ms` | Long | 15000 | 5000–600000 | `:383-391`、`:678-683` |
| `direct_write_single_thread` | Boolean | false | — | `:398-402` |
| `direct_write_multi_thread` | Boolean | false | — | `:409-413` |
| `multi_account_download`（C1） | Boolean | false | 开启有二次风险确认 | `:482-486` |
| `multi_source_download`（C2） | Boolean | false | 依赖 C1；`multiSourceActive()` `:503` | `:496-500` |
| `download_engine` | String | `builtin` | `builtin`/`gopeed` | `:428-435`、`:607-609` |
| `bt_trackers` | String | `""`（空＝内置默认列表） | 换行分隔，只留 udp/http/https/ws/wss | `:441-446`、`:462-475` |
| `bt_dht_enabled` | Boolean | true | — | `:452-456` |
| `preview_engine` | String | `auto` | `auto`/`javafx`/`ffplay` | `:517-528`、`:637-641` |
| `ffmpeg_engine_asked` | Boolean | false | 只提醒一次 | `:538-542` |

- `resetExperimentalFeatures()` `:550`：把上面实验项整体复位（http2 关、64KB、抢占开 12KB/s 15s、直写双关、主页快捷方式关、C1/C2 关）。

---

## 4. 解析历史

- **去重规则**：同一 `url` 在 **1 小时内**已存在则跳过（`ResolveViewModel.kt:958-975`：`existing.maxByOrNull { createTime }`，差值 `< 60*60*1000` 直接 return）。
- **写入时机**：`createSession` 成功之后（`ResolveViewModel.kt:942` `runCatching { recordLinkHistory(s.title) }`，失败不影响解析）；GitHub 走 `:1120`（仓库全名）与 `:1129`（账号 owner）。
- **保留上限**：**未发现任何裁剪逻辑**。`JdbcLinkHistoryDao` 只有 `loadAll/insert/delete/clear`（`AppDatabase.kt:1278-1353`），没有 LIMIT 或定期清理；`LinkHistoryDao` 接口亦无 `trim`（`Daos.kt:180-186`）。→ 历史表会无限增长（推断，依据是检索了全部引用者：`AppDatabase.kt`、`MainScreen.kt:646`、`ResolveViewModel.kt`）。
- **搜索维度**：`url`、`title`、`platform` 三列的**内存子串匹配**（大小写不敏感），**不搜 `pwd`**（`AppDatabase.kt:1311-1319`）；空查询返回全量。
- **排序**：`createTime DESC`（`AppDatabase.kt:1287`）。
- **UI**：`ui/resolve/LinkHistoryDialog.kt`；支持单条删除与清空。

---

## 5. 收藏

- **结构**：扁平表，无标签表、无层级（`Entities.kt:210-232`）。分类就是 `category` 一个字符串字段。
- **预设分类（8 个）**：`未分类`（默认）、`视频`、`文档`、`软件`、`音乐`、`图片`、`压缩包`、`其他`（`BookmarkEntity.PRESET_CATEGORIES` `Entities.kt:228-230`）。
- **自定义分类**：直接往 `category` 写任意字符串；分类列表＝预置 + 库里已出现的去重（`BookmarkViewModel.kt:30-36`）。
- **入口**：收藏页「添加收藏」手填（链接/标题/提取码/自定义分类）、解析详情页「添加至收藏」（标题+分类）、主页快捷方式（同一数据源，`ResolveScreen.kt:126`、`MainScreen.kt:661`）。
- **操作**：`addBookmark/updateCategory/delete`（`BookmarkViewModel.kt:38-77`）；收藏页右键还有「解析」「复制链接」「修改分类」「删除」（`BookmarkScreen.kt:615-635`）。
- **空值规则**：link 必填（空白拒绝）、title 去空格、category 空白→`未分类`（`BookmarkViewModel.kt:45-58`）。

---

## 6. 多账号

- **主键**：`<platform>`（老数据）或 `<platform>-<payload 36 进制时间戳>`（新增）（`MultiAccountEntity.kt:31-32`）。
- **一次登录落到哪一行**（`resolveAccountSlot` `MultiAccountEntity.kt:45-53`）：
  1. 该平台无账号 → 用平台常量 id，`isPrimary=true`，remark 空；
  2. 「添加账号」且已有账号 → 新 id、`isPrimary=false`、remark 空；
  3. 日常重登/过期重登 → **覆盖当前主账号那一行**，继承其 `isPrimary` 与 `remark`（避免每次重登堆失效账号）。
- **主账号唯一性**：`upsert` 写 `isPrimary=true` 时先 `UPDATE ... SET isPrimary=0`（`AppDatabase.kt:333`）；`setPrimary(id)` 同样先清零再置一（`:350-355`）。
- **设置主账号**：`MultiAccountViewModel.setPrimary(platform,id)` `:41` → `AccountDirectory.setPrimary` `:52`。
- **改备注**：`rename(platform,id,remark)` `:45`，trim 后落库；空串＝界面回退昵称。
- **退出账号 + 自动补位**：`AccountDirectory.remove` `:68-75`：删行后若「还有账号但一条都不是主账号」，把 `list(platform)` 的**第一条**（按 `isPrimary DESC, updatedAt DESC` 排序，即最近更新的那条）设为主账号；DB 层另有 `ensurePrimaryExists`（`AppDatabase.kt:390-396`）兜底。
- **退出后清登录态**：删的是该平台**最后一个**账号时，清 JCEF Cookie（`MultiAccountViewModel.kt:67-74`），否则下次打开登录页会被残留 Cookie 自动登回旧账号。
- **添加账号前置**：必须先 `prepareAddAccount`（清该平台网页登录态）再开登录页，且要等清理完成（`MultiAccountViewModel.kt:49-59`）。
- **列表排序**：`ORDER BY isPrimary DESC, updatedAt DESC`（`AppDatabase.kt:311`）；视频表多一层 `platform ASC`（`:804-806`）。
- **视频账号**：同一套规则（`VideoAccountRepository.save` 用 `resolveAccountSlot`，且「平台零账号时即使说添加也算主账号」，`VideoAccountRepository.kt:56-63`）；登录态校验先 `validateCookie`（网络校验）再落库（`:54`）。
- **账号排序/补位差异**：视频 `getActive` ＝ `loadOf(platform).firstOrNull()`，即主账号优先、否则最近更新（`AppDatabase.kt:775-776`）。

---

## 7. CLI 命令组建议

设计前提：CLI **只读优先**，写操作显式开关；所有命令支持 `--json` 输出结构化结果；默认从 GUI 同一份数据（`~/.yunx-desktop/yunx.db` + prefs）读写，不另建库。

### 7.1 `account`

| 子命令 | 参数 | 输出字段 | 读/写 |
|---|---|---|---|
| `account list` | `--platform <id>`、`--kind disk\|video`、`--json` | `platform,id,nickname,remark,isPrimary,updatedAt,credentialMasked`（**不输出凭证本体**） | 读 |
| `account primary` | `--platform`、`--id` | `{ok, previousPrimary}` | 写 |
| `account remark` | `--platform`、`--id`、`--remark` | `{ok, id, remark}` | 写 |
| `account rm` | `--platform`、`--id`、`--yes` | `{ok, newPrimary, clearedCookies}` | 写（默认拒绝，需 `--yes`） |
| `account export` | `--password`（≥8）、`--scope logged-in\|all`、`--out <file>` | 密文文件路径 + `{platforms,count}` | 读（导出）；文件含凭证，**默认权限 0600** |
| `account import` | `--file`、`--password` | `{ok, imported, skipped, failed[]{platform,reason}}` | 写 |
| `account set` | `--kind video`、`--platform`、`--cookie-file` | `{ok, nickname}`（必须通过 `validateCookie` 网络校验，`VideoAccountRepository.kt:54`） | 写 |

**只能读不能写**：`nickname`（平台下发）、`id`（生成规则固定）、`authType`（由登录方式决定）、密钥档位以外的密钥内容。

### 7.2 `history`

| 子命令 | 参数 | 输出 | 读/写 |
|---|---|---|---|
| `history list` | `--query`、`--platform`、`--limit N`、`--since`、`--json` | `id,url,title,platform,pwd,createTime` | 读 |
| `history rm` | `<id>` 或 `--all-matching --query`、`--yes` | `{deleted}` | 写 |
| `history clear` | `--yes`、`--keep <n>`（扩展：保留最近 n 条） | `{deleted}` | 写（危险） |

搜索沿用上游三维：`url`/`title`/`platform`；`pwd` 不参与匹配（§4）。

### 7.3 `favorite`

| 子命令 | 参数 | 输出 | 读/写 |
|---|---|---|---|
| `favorite list` | `--category`、`--platform`、`--query`、`--json` | `id,link,title,platform,pwd,category,createTime` | 读 |
| `favorite add` | `--link`、`--title`、`--pwd`、`--category` | `{ok,id}` | 写 |
| `favorite mv` | `--id`、`--category` | `{ok,category}` | 写 |
| `favorite rm` | `--id`、`--yes` | `{ok}` | 写 |
| `favorite categories` | — | `preset[8] + custom[]` | 读 |

### 7.4 `settings`

| 子命令 | 参数 | 说明 |
|---|---|---|
| `settings get` | `[--key <k>]`、`--all`、`--json` | 读 prefs；`--all` 输出 §3 全表 |
| `settings set` | `<key> <value>` | 按 §3 的类型与范围校验（越界直接报错，不静默 coerce——与上游 `coerceIn` 行为不同，CLI 侧要显式） |
| `settings reset-experimental` | — | 等价 `resetExperimentalFeatures()` |
| `settings dirs` | — | 输出 `dataDir/dbDir/cacheDir/filesDir/logsDir`（`AppContext.kt:24-65`） |

**只读（不建议 CLI 写）**：`db_encryption_level`（切档会重新包裹密钥，失败风险高）、`storage_db_dir`/`storage_cache_dir`（需重启 + 文件搬迁）、`proxy_*`（改了立即影响全局网络）、`close_behavior`/`window_*`/`theme_*`（纯 GUI 语义）。

**分享有效期中性码**（写分享参数时用）：`1`=永久、`2`=1 天、`3`=7 天、`4`=30 天（`ShareExpire.kt:28-40`）；各平台必须经 `ShareExpire` 转换，**禁止直传**（`ShareExpire.kt:9-21`）。

### 7.5 `announcement`

| 子命令 | 参数 | 输出 | 读/写 |
|---|---|---|---|
| `announcement list` | `--page`、`--page-size`（≤100）、`--unread`、`--json` | `total,page,totalPages,hasMore,list[]{id,title,summary,publishAt,isPinned,viewCount,author}` | 读（**注意：计入服务端客户端启动数**） |
| `announcement show` | `<id>`、`--raw`（不渲染 Markdown） | `{id,title,content,images[],publisher,viewCount}` | 读（**副作用：viewCount+1**） |
| `announcement read` | `<id>` | `{ok,unread}` | 写本地 prefs |
| `announcement mark-all-read` | — | `{ok,added}` | 写本地 prefs |
| `announcement unread-count` | — | `{count}` | 读（离线：本地 prefs + 上次列表） |

**约束**：`list` 不得轮询（`AnnouncementApi.kt:21`）；`--no-impersonate` 之类开关无意义，服务端按 `X-Client-Platform: desktop` 分流，CLI 必须带同头，否则拿到手机端公告（`AnnouncementApi.kt:42-45`）。

### 7.6 `log`

| 子命令 | 参数 | 输出 | 读/写 |
|---|---|---|---|
| `log export` | `--out <dir>`、`--diagnostic` | 导出文件绝对路径 | 读（写新文件） |
| `log tail` | `--lines N`、`--follow` | 主日志尾部 | 读 |
| `log diag list` | `--module db\|crypto\|download\|webview\|network\|operation` | 文件清单 + 大小 | 读 |
| `log clear` | `--yes`、`--keep-backup` | `{cleared}` | 写（危险，默认拒绝；上游 `clearLog()` 会截断并删 `.1.log`） |

**脱敏**：对外输出日志前必须过 `LogRedactor`（URL 只留 scheme+host+port、`cookie/authorization/token/bduss/stoken/__puus/sign` 一律 `<redacted>`，`LogRedactor.kt:7-28`）。CLI 若自带导出，应复用这套正则。

### 7.7 读写边界总表

| 能力 | CLI 建议 |
|---|---|
| 解析/列目录/取链/预览 URL | 只读，随便调 |
| 下载入队、暂停/继续/删除任务 | 写了 `download_task`，可做；删本地文件需 `--delete-file` |
| 转存、重命名、移动、删除云端文件、创建分享 | 都是**云端不可逆写**，必须 `--yes`/`--force`，且默认不提供批量无提示版本 |
| 账号增删改 | 本地写；`import` 会覆盖同 id 行，需打印 diff 让用户确认 |
| 认证导出 | 产出含全部凭证的密文文件，**默认 0600 + 不落 stdout** |
| 设置 | 白名单可写（§7.4），高影响键只读 |
| 公告 | 列表/详情只读（含服务端副作用），已读标记写本地 |
| 日志 | 导出只读，清空需确认 |
| 引擎内核、更新包 | 属安装动作，建议另设 `--install` 显式子命令，不混在默认流程里 |
| GUI 专属（扫码登录、网页登录、剪贴板弹窗、在线预览、关机倒计时弹窗、插件劫持确认） | 不做等价实现；以 `account import`、输出直链、`--yes` 自动入队替代 |

---

## 8. 未确认清单

1. **解析历史是否有上限**：代码里没找到裁剪逻辑，但可能存在我没读到的批次清理（如某个 VM 的启动逻辑）。目前判「无上限」，标**中**信度。
2. **`ShareDetailScreen.kt` 的实际文件位置**：任务里写的是 `ui/screens/ShareDetailScreen.kt`，实际在 `ui/resolve/ShareDetailScreen.kt`（`ui/screens/` 下无此文件）。已按实际路径读。
3. **`SettingsViewModel`**：仓库里**没有**这个文件；设置页直接持有 `SettingsRepository` 实例并就地读写（`SettingsScreen.kt:190` `remember { SettingsRepository() }`）。因此没有设置层 VM 可供 CLI 复用，CLI 需自己实现键校验。
4. **`AnnouncementTime.kt`** 只做时间展示（相对时间/格式化），未逐行读，不影响功能面。
5. **各平台 `*CloudViewModel` 是否全部同构**：抽读了夸克与 115（分享参数确实不同：115 只有有效期），其余 8 个按注释与工厂签名判为同构，未逐个核对。
6. **`/hook` 的 `mime`/`rootDomain` 后续用途**：只读到接收与透传（`BrowserBridge.submit`），未追到落库字段。
7. **`download_task` 的 `requestHeadersJson` 加密动作位置**：字段注释（`Entities.kt:168,183`）与 `SecureAccountDaos` 的 purpose 列表都指向有加密，但加密调用点应在 `DownloadManager` 内（218KB 未逐行读），**具体函数名未确认**。