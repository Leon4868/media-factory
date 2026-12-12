# Media Factory 本地 Web 控制台（`console`）使用手册

`console` 是为 `E:\media-factory` 自动化自媒体工厂打造的本地 Web 工作室控制台，用于集中预览流水线产物、编辑队列元数据、抽检视频成片与执行多平台安全发布，方便在工作日碎片时间高效穿插操作。

---

## 一、设计原则与核心特性

1. **零额外付费、完全离线可用**
   - 后端仅基于项目现有 Python 3.11 环境（内置 `aiohttp`、`PyYAML`、`jsonschema`、`pytest`）；
   - 前端采用纯原生 HTML5 / CSS3 / ES6+ 模块编写，无构建步骤、无外部 CDN、无 npm 在线依赖、不引入任何付费第三方服务。
2. **目录所有权绝对隔离**
   - 所有新增代码与入口统一归属 `console/`、根目录 `start_console.ps1` 与 `start_console.bat`；
   - **不修改** `radar/`、`trackA/`、`novel/`、`render/`、`publish/`、`common/`、`vendor/` 下的任何现有文件，完全保留原有 CLI 参数与自测基线。
3. **严格遵循 `docs/CONTRACT.md` 数据契约**
   - 所有在线编辑写回（`candidates.json`、`inbox.txt`、`meta.json`）在落盘前均执行强类型与业务规则校验；
   - 保留未知扩展字段（Round-Trip 保真），并采用“同目录临时文件 + `os.replace()`”原子写入，配合路径级并发锁防止数据损坏。
4. **全简体中文交互与深/浅双主题**
   - 控制台界面、状态提示、接口错误说明与使用文档全部采用简体中文，支持深色工作室主题与浅色主题一键切换。

---

## 二、一键启动方式

### 方式 1：Windows 双击启动（最简单）

在资源管理器中直接双击项目根目录的 **`start_console.bat`**，或在终端中运行：

```bat
E:\media-factory\start_console.bat
```

脚本会自动切换 UTF-8 代码页（`chcp 65001`）、绕过 PowerShell 执行策略限制调用 `start_console.ps1`；若发生异常退出，窗口会自动暂停并展示退出码以便排查。

### 方式 2：PowerShell 脚本启动（支持自定义参数）

```powershell
cd E:\media-factory

# 默认启动：监听 127.0.0.1:8787 并自动打开浏览器
.\start_console.ps1

# 自定义端口与主机，并禁止自动打开浏览器
.\start_console.ps1 -HostAddr 127.0.0.1 -Port 8790 -NoBrowser

# 指定隔离工作区目录启动（适合测试或演练）
.\start_console.ps1 -Workspace "E:\temp_workspace" -NoBrowser

# 运行控制台离线自动化自测
.\start_console.ps1 -Selftest
```

`start_console.ps1` 支持的命名参数：

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `-HostAddr` | `string` | `"127.0.0.1"` | 监听主机地址（建议保持本地回环地址） |
| `-Port` | `int` | `8787` | 监听端口（传 `0` 可由系统自动分配空闲端口） |
| `-Workspace` | `string` | `""` | 覆盖默认的 `workspace/` 目录路径 |
| `-NoBrowser` | `switch` | `false` | 启动后不自动打开系统默认浏览器 |
| `-Selftest` | `switch` | `false` | 不启动服务，直接运行 `python -m console.selftest` |

> **自动环境注入**：`start_console.ps1` 会自动检测并 dot-source 加载 `common\env.ps1`，确保 `vendor\ffmpeg\bin`、`vendor\deno` 与 UTF-8 编码就绪。

### 方式 3：原生 Python 模块启动

```powershell
cd E:\media-factory
. .\common\env.ps1

python -m console --host 127.0.0.1 --port 8787
```

支持通过以下命令行参数或环境变量覆盖配置：

- `--host`：监听地址（默认 `127.0.0.1`）
- `--port` / `MEDIA_FACTORY_CONSOLE_PORT`：监听端口（默认 `8787`）
- `--workspace` / `MEDIA_FACTORY_WORKSPACE`：覆盖 `workspace/` 路径
- `--assets`：覆盖品牌素材 `assets/` 路径
- `--no-browser` / `MEDIA_FACTORY_NO_BROWSER=1`：禁止自动拉起浏览器

服务启动后，在浏览器访问 **`http://127.0.0.1:8787/`**（或终端输出提示的实际地址）即可使用。

---

## 三、六大功能模块说明

控制台采用「左侧导航 + 顶部全局状态栏 + 底部可收起任务终端抽屉」布局。所有 CLI 子进程均在后台异步调度（并发上限 2），运行任务期间可随时切换页面抽检视频，互不阻塞。

### 1. 全局总览（`overview`）
- **流水线漏斗卡片**：实时汇总候选数、已勾选数、Track A 批次、怪谈小说连载、中间产物（`02_processing/`）、待发成品（`03_ready/`）、已归档（`04_published/`）与发布日志成功/失败统计。
- **碎片时间 3 分钟快捷操作台**：一键触发雷达离线演示（`radar.run --offline-sample`）、弹窗抽检最新待发成片、触发发布干跑预览（`publish.run --dry-run`）或执行发布环境体检（`publish.doctor`）。
- **频道名片与近期动态**：展示 Dreamlet Verse（`@dreamletverse`）频道推荐品牌资产、最近控制台后台任务与最新发布日志摘要。

### 2. 爆款雷达（`radar`）
- **候选池双视图浏览**：读取 `workspace/01_inbox/candidates.json`，支持卡片/表格切换，展示封面、标题、作者、来源、路由、时长、播放/点赞/粉丝/互动比与综合评分；支持按来源、路由、勾选状态、关键词筛选及多维度排序。
- **批量勾选与原子写回**：直接勾选或调整候选条目路由，点击保存后调用 `PATCH /api/radar/candidates` 通过契约校验并原子写回磁盘（完整保留扩展字段）。
- **手动链接 `inbox.txt` 编辑**：当 `workspace/01_inbox/inbox.txt` 尚不存在时可直接新建编辑；保存时逐行校验 `#` 注释与 `http://`/`https://` 格式，错误会明确标注行号。
- **任务与页面联动**：支持触发 `radar run`（含 `--offline-sample`、来源筛选、条数限制等）与 `radar render`，并可内嵌或新开查看生成的 `radar.html`。

### 3. 轨道 A 视觉奇观（`trackA`）
- **批次管理**：自动扫描 `workspace/01_inbox/veo_prompts/` 与 `veo_clips/`，展示各批次（如 `wl_b01`）赛道、种子及镜头齐备统计（`complete` / `partial` / `empty`）。
- **分镜头 Prompt 与片段预览**：左侧列表展示 Idea 缩略图、中英标题与 BGM 建议；右侧可一键复制每条镜头的英文 Veo Prompt、直接播放对应 `idea_XX_shot_N.mp4` 片段（支持 HTTP 206 视频拖动）、查看 `meta_hint.json` 与 `handoff_commands.ps1`。
- **任务触发与辅助页**：支持触发 `trackA gen`、`trackA ingest`（支持干跑）、`trackA handoff`、`trackA selftest`，以及预览 `*_helper.html`、`*.md` 与 `preview.html`。

### 4. 规则怪谈小说与 AI 漫剧（`novel`）
- **系列与动态集数切换**：自动读取 `workspace/novels/<series_id>/`（默认 `midnight_mart`），并根据大纲、章节与分镜文件动态列出全部可用集数。
- **四大子页签**：
  1. **世界观与规则锁（`bible.json`）**：展示前提、表层规则、隐藏真相及统一视觉锚点 `visual_anchor`（支持一键复制）。
  2. **分集大纲（`outline.json`）**：以卡片展示每集核心规则 `focus_rule`、剧情梗概与结尾悬念 `cliffhanger`。
  3. **章节正文（`chapters/epXX.md`）**：对 HTML 转义后的安全 Markdown 阅读器与字数统计。
  4. **分镜与 Flow 抽卡（`storyboards/epXX_storyboard.json`）**：展示节拍、画面描述、中英旁白、一键复制 `veo_prompt`、`clips/epXX/` 片段预览及内嵌 `*_helper.html` 抽卡辅助页。
- **任务触发**：支持一键运行 `novel outline`、`novel write`、`novel storyboard`、`novel assemble` 及 `novel selftest`。

### 5. 成片渲染与品牌资产（`render`）
- **待发布成片抽检与 `meta.json` 编辑（`03_ready/`）**：左侧切换待发任务，右侧竖屏 9:16 播放器（支持切换双语版本如 `video_zh.mp4`）与可视化 `meta.json` 表单编辑器（支持编辑中英标题/简介/标签、路由、AI 声明与多平台 `targets[].publish_at` 排期）。保存前强制通过 `CONTRACT.md` 与 `publish` 规则校验（如 target 的 `lang` 对应 `title_<lang>` 不能为空、媒体路径不能逃逸出当前 job 目录）。
- **处理中产物（`02_processing/`）**：快速查看 `render_info.json`、`copy.json` 与 `subs.ass` 字幕预览。
- **品牌素材库（`assets/brand/`）**：展示 `dreamlet_verse` 频道头像（高亮推荐 `avatar_dreamlet_2.png`）、横幅与品牌说明，并将历史归档 `archive_wonderloop` 折叠展示。
- **任务触发**：支持运行 `render from-candidates`、`render selftest` 及预览 `review_*.html`。

### 6. 多平台发布队列与归档（`publish`）
- **环境与账号就绪度**：展示脱敏账号徽章（如 `YouTube: main`、`抖音: main`），支持一键执行 `publish doctor` 检查运行环境。
- **发布排期（`publish plan`）**：配置起始时间、每日条数、时间抖动与平台过滤，支持先干跑预览再写回排期。
- **待发布队列矩阵**：按任务、平台、账号与语言查看排期时间与当前状态。
- **安全外发操作区**：主按钮固定为 **「干跑预览（Dry-Run）」**，危险按钮 **「真实发布（执行外发）」** 必须经过前端与后端双重确认（详见第四节）。
- **已归档成片与执行日志（`04_published/`）**：预览已归档双语成片（兼容 `<job_id>__YYYYMMDDTHHMMSS` 归档目录），并支持按状态、平台、任务 ID 筛选自动剥离 ANSI 颜色控制符后的 `publish_log.jsonl` 日志。

---

## 四、安全机制说明

1. **Dry-Run 优先与真实发布两阶段二次确认**
   - `publish.run` 任务默认强制 `dry_run = true`；后端对 `dry_run` 执行严格原生布尔类型校验（传入 `"false"`、`0` 等非布尔值将直接返回 HTTP `422` 拒绝）。
   - 执行真实外发（`dry_run === false`）时，必须通过两步校验：
     1. 前端先调用 `POST /api/publish/confirm-token`（绑定 `platform`、`job`、`limit`、`no_move`、`force` 的 SHA-256 参数摘要），后端计算实际将外发的目标明细并生成一次性高熵 `confirm_token`（有效期 **120 秒**）；
     2. 确认弹窗展示本次真实涉及的账号与目标列表及风险警告，用户须勾选确认并输入精确短语 **`确认真实发布`**；
     3. 提交 `POST /api/tasks/run` 时，后端校验令牌存在、未过期、未重放、参数哈希完全匹配且短语一致，验证通过后原子销毁令牌并拉起真实发布进程；任一不符均返回 HTTP `403`。
   - 同一时间最多仅允许 1 个 `publish.run` 任务排队或运行，防止重复外发（并发触发返回 HTTP `409`）。
2. **本地回环隔离与 CSRF / DNS Rebinding 防护**
   - 服务默认仅绑定 `127.0.0.1`，不设置 `Access-Control-Allow-Origin: *`；
   - 中间件强制检验请求头 `Host` 与 `Origin` / `Referer` 必须属于本地回环（`127.0.0.1`、`localhost`、`::1`）；
   - 所有写接口（`POST` / `PUT` / `PATCH` / `DELETE`）强制要求 `Content-Type: application/json`。
3. **路径白名单沙箱与敏感凭据零暴露**
   - 所有文件读取与媒体流请求均经 `safe_resolve_under` 校验，仅限 `workspace/` 或 `assets/` 目录内，拦截 `..`、绝对路径、Windows 盘符与冒号（如 `C:foo` / ADS 流）、UNC 路径及空字符；
   - 黑名单严禁暴露 `publish/cookies/`、`*.yaml`、`*.yml`、`*.cookie`、`*secret*`、`*token*`、`.env`、`_logs/` 等文件，对外仅展示脱敏的平台账号别名。
4. **前端防 DOM XSS**
   - 前端禁止将 API 返回的标题、作者、日志、错误信息直接拼接进 `innerHTML`，统一通过 `textContent` 与转义渲染处理。

---

## 五、HTTP API 速查（概览）

| 分类 | 接口路径 | 说明 |
| --- | --- | --- |
| 基础与流媒体 | `GET /`、`GET /static/{path}` | 控制台首页与原生静态资源 |
| 基础与流媒体 | `GET /api/media/{root}/{rel_path}` | 安全读取 `workspace` / `assets` 文件，支持 HTTP `206 Range` 视频流 |
| 健康与总览 | `GET /api/health`、`GET /api/overview`、`GET /api/brand` | 服务健康与 FFmpeg 状态、全局统计、品牌素材列表 |
| 爆款雷达 | `GET /api/radar`、`PATCH/PUT /api/radar/candidates`、`PUT /api/radar/inbox` | 读取候选池与读写写回 |
| 轨道 A | `GET /api/trackA`、`GET /api/trackA/batches/{batch}` | 批次列表、Prompt、片段与辅助页面 |
| 小说与漫剧 | `GET /api/novel/series`、`GET /api/novel/series/{series_id}` | 系列设定、大纲、章节、分镜与片段 |
| 成片渲染 | `GET /api/render/jobs`、`PUT /api/render/ready/{job_id}/meta` | 待发/处理中任务列表与 `meta.json` 校验保存 |
| 多平台发布 | `GET /api/publish/state`、`POST /api/publish/confirm-token` | 发布队列/归档/日志查询与申请真实发布令牌 |
| CLI 任务调度 | `GET /api/tasks`、`POST /api/tasks/run`、`GET /api/tasks/{id}`、`POST /api/tasks/{id}/cancel` | 白名单异步任务触发、增量日志读取与取消 |

---

## 六、离线自动化验收与自测命令

控制台内置的所有自动化测试均在**隔离临时目录**运行，**完全不依赖外网、不依赖真实平台登录态，也绝不修改真实 `workspace/` 数据**。

```powershell
cd E:\media-factory
. .\common\env.ps1

# 1. 一键运行控制台独立离线自测（推荐日常快速验真）
.\start_console.ps1 -Selftest
# 或直接执行：
python -m console.selftest

# 2. 运行控制台完整 pytest 验收测试集
python -m pytest console/tests -q

# 3. 既有 5 大核心模块零回归基线验证
python -m radar --help
python -m trackA --help
python -m novel --help
python -m render --help
python -m publish --help

python -m pytest radar trackA/tests novel/tests publish/tests render/tests -q

python -m trackA selftest
python -m novel selftest
python -m render selftest
python -m publish doctor
python -m publish run --dry-run

# 4. 前端全部 JS 文件语法检查（需本机 Node.js）
Get-ChildItem console\static -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }
```

---

## 七、常见问题排查

1. **端口 `8787` 已被占用导致启动失败**
   - 换用其他端口启动：`.\start_console.ps1 -Port 8790` 或设置环境变量 `$env:MEDIA_FACTORY_CONSOLE_PORT = "8790"`；
   - 或排查占用进程：`netstat -ano | findstr :8787`，确认是否为此前未关闭的后台控制台实例。
2. **顶部状态栏提示 FFmpeg 未就绪**
   - 确认 `E:\media-factory\vendor\ffmpeg\bin\ffmpeg.EXE` 存在且完整；
   - 控制台启动时会自动注入 `vendor\ffmpeg\bin` 与 `vendor\deno` 到 `PATH`，也可手动先执行 `. .\common\env.ps1` 后运行 `ffmpeg -version` 排查。
3. **直接运行 `.\start_console.ps1` 被 PowerShell 执行策略拦截**
   - 可改用双击或运行 **`start_console.bat`**（内置 `-ExecutionPolicy Bypass`）；
   - 或在 PowerShell 中一次性放宽当前用户脚本策略：`Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned`。
4. **访问控制台接口返回 HTTP `403`（Host / Origin 校验失败）**
   - 本控制台出于安全设计仅允许通过本机回环地址访问，请确保浏览器地址栏为 `http://127.0.0.1:8787/` 或 `http://localhost:8787/`，不要使用局域网 IP 或自定义域名代理访问。
5. **视频预览无法拖动进度条**
   - 检查视频文件是否真实存在且非 0 字节；如使用代理工具，请确保未剥离 `Range` / `Content-Range` 请求与响应头。
