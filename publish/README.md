# publish — Media Factory 统一发布器

读取 `workspace/03_ready/<job_id>/meta.json`，按 `targets` 把同一个成片分发到 **YouTube（官方 API）** 和 **抖音 / 小红书 / 视频号 / 快手 / B站（封装 social-auto-upload）**，
发布完成后把整个 job 目录移到 `workspace/04_published/`，并追加 `publish_log.jsonl`。数据契约见 [`docs/CONTRACT.md`](../docs/CONTRACT.md)。

```
03_ready/<job_id>/{video.mp4,cover.jpg,meta.json}
        │  python -m publish plan     → 给每个 target 分配 publish_at（黄金时段 + 抖动 + 同账号最小间隔）
        │  python -m publish run      → 校验 → 适配器 → 逐目标写日志 → 全部完成后归档
        ▼
04_published/<job_id>/   +   04_published/publish_log.jsonl
```

| 平台 | 实现 | 定时发布 | AI 声明 |
| --- | --- | --- | --- |
| youtube | YouTube Data API v3（`adapters/youtube.py`） | 官方：`private` + `publishAt` | `containsSyntheticMedia=ai_generated` ✅ |
| douyin | social-auto-upload 经启动器封装 | ✅ 上游 `--schedule` | ✅ `--declaration 内容由AI生成`（已 patch 成按 `ai_generated` 决定） |
| tencent（视频号） | 同上 | ✅ | ✅ 「视频标注：含AI生成内容」（已 patch 成按 `ai_generated` 决定） |
| xiaohongshu | 同上 | ✅ | ⚠️ wrapper patch 尝试勾选，**未在真机验证**，需人工复核 |
| kuaishou | 同上 | ✅ | ❌ 上游不支持，需手动补勾 |
| bilibili | 同上，或 `biliup` 适配器（骨架） | ✅ | ❌ 上游/biliup 均无专用参数，需手动补勾 |
| x | 占位适配器（`NotImplemented`，记为 `skipped`） | – | – |

## 1. 安装

```powershell
cd E:\media-factory
pip install -r publish/requirements.txt          # 发布器本体（Python 3.11）
python -m publish setup-domestic                  # 国内平台：建 publish/.venv_sau、装上游依赖、装 chromium（网络慢可加 --mirror）
python -m publish doctor                          # 环境自检（不触网）
```

`vendor/social-auto-upload` 已 `git clone` 到位（**只读，不改上游代码**），当前 commit：`ea11309`（2026-11-27）。
上游要求 Python 3.10–3.12，所以国内平台跑在独立 venv 里，不污染发布器环境。

## 2. 日常流程

```powershell
# ① 给所有就绪 job 排期（国内按北京时间黄金时段，海外按美东黄金时段；写回 meta.json 的 targets[].publish_at）
python -m publish plan --ready workspace/03_ready --start "2026-12-14 12:00" --per-day 3 --jitter-min 30
#    加 --dry-run 只看不写；--seed 42 可复现；--overwrite 重排已有时间；--platform youtube,douyin 只排部分平台

# ② 干跑：不触网、不启动浏览器、不写日志、不移动文件。校验 meta、文件、字段、时间，并打印将执行的动作/命令
python -m publish run --dry-run
python -m publish run --dry-run --platform youtube,douyin --job demo_00

# ③ 真正发布
python -m publish run
python -m publish run --platform youtube           # 只发 YouTube，其余目标保持 pending

# ④ 查看队列（计划时间 + 最近一次发布状态）
python -m publish status
```

退出码：`0` 全部正常；`1` 有失败或校验未通过。

### 重试与归档规则

* 每个目标发完**立即**追加一行日志（中途崩溃不丢记录）。
* 重跑 `run` 只会重试**未完成**的目标：日志里已 `success`/`skipped` 的 `(platform, account)` 不会重复发布。
* 只有 meta 里**所有** target 都完成（`success`，或 `skipped` 且 `archive.allow_skipped: true`）才整体移动到 `04_published/<job_id>/`；
  目标目录已存在时加 `__时间戳` 后缀，不覆盖。`--no-move` 可禁止归档。
* 已过期 / 距现在短于平台最小提前量的 `publish_at` **不会偷偷改成立即发布**，而是记为失败（`error_type=validation`），提示重新 `plan`。

### publish_log.jsonl 字段

每行一个 JSON：`ts`（UTC）、`job_id`、`platform`、`account`、`lang`、`status`（`success|failed|skipped`）、`success`（布尔）、
`publish_at`、`video_id`、`url`、`error`、`error_type`（`auth|quota|validation|precheck|not_implemented|unexpected|error`）、
`ai_generated`、`ai_declaration`（`confirmed|not_needed|unconfirmed|attempted_unverified|manual_required|failed_manual_required`）、`extra`（隐私状态、警告、输出尾部等）。

> 国内平台上游 CLI 只打印 `upload submitted`，**不返回作品链接/ID**，所以这些记录的 `url`/`video_id` 为 `null`（B 站走 biliup 适配器时会尝试解析 BV 号）。请到各平台创作中心核对。

## 3. YouTube（海外）

### 3.1 一次性准备（需要你本人操作）

1. 打开 <https://console.cloud.google.com/> → 新建项目。
2. 「API 和服务」→「库」→ 启用 **YouTube Data API v3**。
3. 「OAuth 同意屏幕」：用户类型选 **外部**，填应用名与邮箱；在「测试用户」里加入**要发布的 Google 账号**。
   * ⚠️ 同意屏幕保持「测试」状态时，**refresh token 7 天后过期**，届时会报 `invalid_grant`，需重新 `auth`。想长期免维护可点「发布应用」（自用小范围无需验证即可，会有「未验证」警告页）。
4. 「凭据」→ 创建凭据 → **OAuth 客户端 ID** → 应用类型 **桌面应用** → 下载 JSON。
5. 把文件保存为 **`publish/cookies/youtube/client_secret.json`**（该目录已 gitignore）。某个账号要用不同的 OAuth 客户端时，另存为 `client_secret_<别名>.json`。
6. 授权（每个账号别名各做一次，会打开浏览器让你登录并授权；token 存 `publish/cookies/youtube/token_<别名>.json`）：
   ```powershell
   python -m publish auth youtube --account main
   python -m publish auth youtube --account brand2     # 第二个频道 / 账号
   ```
   授权页选择**目标频道所属的账号**；无浏览器环境可加 `--no-browser` 自己复制链接。

meta.json 里 `targets[].account` 写别名（如 `main`）即可对应到 token。

### 3.2 上传行为

* 标题自动补 ` #Shorts`（已含则不重复，总长 ≤100）；描述末尾补 `#Shorts` 与最多 3 个 hashtag。
* `categoryId` 默认 `24`（Entertainment，`youtube.category_id` 可改）；`selfDeclaredMadeForKids=false`；`containsSyntheticMedia = meta.ai_generated`。
* 有 `publish_at`：`privacyStatus=private` + `publishAt`（RFC3339 UTC）= YouTube 官方定时发布。**没有** `publish_at` 时使用 `youtube.immediate_privacy`（默认 `private`，防止误公开；确认无误后可改 `public`）。
* 有 `cover_path` 且 `youtube.set_thumbnail: true` 时调用 `thumbnails.set`；失败只告警（自定义缩略图需频道通过手机验证）。
* 断点续传（8MB 分块），对 5xx / 网络抖动指数退避重试。
* 若 API 拒绝 `containsSyntheticMedia` 字段会自动降级为不带该字段重试，并在日志 `extra.warnings` 里提示。

### 3.3 错误与限制（会写进日志的清晰报错）

| 现象 | 日志 `error_type` | 处理 |
| --- | --- | --- |
| `quotaExceeded` / `dailyLimitExceeded` / `rateLimitExceeded` | `quota` | 默认每日 10,000 单位，一次 `videos.insert` 约 1,600 单位（≈6 个/天，以官方配额表为准），太平洋时间 0 点重置；调小 `--per-day` 或申请提高配额 |
| `uploadLimitExceeded` | `quota` | 频道每日上传数上限，次日再试 |
| 缺少 / 损坏 token、`invalid_grant`（过期/被撤销） | `auth` | 报错里直接给出 `python -m publish auth youtube --account <别名>` |
| 401 / 403 | `auth` / `error` | 按报错信息处理 |

> ⚠️ **未经审核的 API 项目**：Google 规定 2020‑07‑28 之后创建、且未通过 [API 合规审核](https://support.google.com/youtube/contact/yt_api_form) 的项目，通过 API 上传的视频会被**锁为私享**，定时发布也不会公开。要真正公开发布，需要提交审核表（免费）；在此之前用本工具上传的视频需要你在 Studio 里手动改公开。这是 YouTube 平台策略，无法在代码侧绕过。

## 4. 国内平台（social-auto-upload 封装）

### 4.1 上游真实接口（以仓库代码为准，commit `ea11309`）

调研结论（读的是 `README.md`、`docs/CLI.md`、`sau_cli.py`、`sau_commands/*.py`、`uploader/*/main.py`）：

* 入口是统一 CLI **`sau <platform> <action>`**（`sau_cli.py` + `sau_commands/<平台>.py`，argparse），不再是旧版 README 里的 `examples/*.py` / Flask 后端。
  登录 `login --account <名>`、校验 `check --account <名>`、发布 `upload-video --account --file --title [--desc --tags a,b --schedule "YYYY-MM-DD HH:MM" --thumbnail ...]`。
* 浏览器自动化用的是 **patchright**（Playwright 的反检测分支），不是 selenium；依赖以 `pyproject.toml` 为准（`requirements.txt` 是旧版遗留，勿用）。
* `--schedule` 一律是**北京时间**、精确到分钟；传了就走平台的定时发布，不传立即发布。本封装统一把 `publish_at` 换算成北京时间再传。
* 每个平台 `upload-video` 的专有参数：抖音 `--declaration/--thumbnail-landscape/--thumbnail-portrait/--product-link/--collection`；视频号 `--short-title/--category/--draft/--collection`；B 站 **`--tid` 必填、`--desc` 必填**；小红书标签**最多 10 个**（上游硬限制）。
* 上游所有模块 `from conf import ...`，但仓库只带 `conf.example.py`；cookie 固定写到 `<BASE_DIR>/cookies/<平台>_<账号>.json`。
* 登录：二维码图片 / 有头浏览器；抖音发布中遇到短信验证会读 `verify_code.txt`（在运行时目录 `publish/_runtime/sau/` 下）或在终端提示输入。**B 站登录必须在交互终端**。
* 上游只打印 `... upload submitted`，不返回作品链接/ID。
* 上游也带了一个 `sau youtube`（浏览器自动化、定时「开发中」），本项目**不用它**，YouTube 走官方 API。

### 4.2 wrapper 实现（不改 vendor 源码）

`publish/adapters/domestic.py` 通过 subprocess 调用 `publish/adapters/_sau_launcher.py`（运行在 `.venv_sau` 里），启动器在 import 上游前后做三件事：

1. **conf 垫片**：用 `conf.example.py` 的值生成 `conf` 模块，`BASE_DIR` 指向 `publish/_runtime/sau`，上游产生的 `verify_code.txt`、调试截图、`qrcode.png` 不会弄脏 vendor。可在 `config.yaml` 的 `domestic.conf_overrides` 里覆盖 `LOCAL_CHROME_PATH`、`BROWSER_LAUNCH_ARGS` 等。
2. **cookie 重定向**：替换 `sau_commands.arguments.resolve_account_file`，cookie 落到 **`publish/cookies/<platform>/<account>.json`**（gitignored）。platform 取值 `douyin|xiaohongshu|kuaishou|tencent|bilibili`。
3. **AI 声明 patch**（见下）。

登录（扫码）封装：

```powershell
python -m publish login douyin --account dy1          # 默认有头浏览器；终端/弹窗里扫码
python -m publish login xiaohongshu --account xhs1
python -m publish login kuaishou --account ks1
python -m publish login tencent --account wx1         # 视频号
python -m publish login bilibili --account bl1        # 须在真实交互终端里执行，扫码
python -m publish login douyin --account dy1 --check  # 校验登录态（会联网并启动无头浏览器）
```

### 4.3 AI 声明：上游的坑与我们的处理

读代码发现上游对声明是**写死**的，与内容是否 AI 生成无关：

| 平台 | 上游行为 | 本封装的处理 |
| --- | --- | --- |
| 抖音 | `upload_video` 里无论如何都强制选「内容由AI生成」（`uploader/douyin_uploader/main.py` 1049 行附近）；CLI 另有 `--declaration` | patch `apply_self_declaration`：`ai_generated=true` → 传 `--declaration` 并确认；`false` → **不声明**。失败时上游会抛错拒绝发布（更安全） |
| 视频号 | 写死选「含AI生成内容」（`apply_original_statement`），失败只告警 | patch：`true` → 选 `tencent_label`；`false` → 跳过。是否真的选中以日志里的「视频标注已选择」为准（`ai_declaration=confirmed/unconfirmed`） |
| 小红书 | 写死声明「**来源转载**」且来源名为空（`check_original_declaration`），对原创/AI 原创是**错误声明** | patch：`true` → 尝试点「添加内容类型声明」→ 选 `xiaohongshu_ai_label`（默认「笔记含AI合成内容」）；`false` → 不声明任何类型。**页面文案与流程未在真机验证**，日志标 `attempted_unverified`，请人工复核 |
| 快手 | 无声明能力 | 不能自动勾选 → 日志 `ai_declaration=manual_required`，发布后到快手创作者中心手动补勾 |
| B 站 | 无声明能力（biliup 也没有专用参数） | 同上 `manual_required` |

* `ai_declaration.unsupported_policy: fail` 可让「不支持自动声明的平台 + ai_generated=true」直接拒绝发布，避免漏声明。
* 如果上游改版导致 patch 目标不存在，`python -m publish doctor`（上游自检）会显示 `MISSING ...`，请据此调整 `_sau_launcher.py`。
* B 站如需自动声明：用 `biliup` 的 `--extra-fields '<JSON>'` 透传（`domestic.bilibili.extra_fields`），但**字段名需要你在网页端投稿时抓包确认**，我没有可验证的真实字段名，不瞎填。

### 4.4 B 站：sau vs biliup 对比结论

实测下载了 biliup 1.3.8（`biliupR-v1.3.8-x86_64-windows.zip`）并读了 `biliup upload --help`；上游 `sau bilibili` 的实现（`sau_commands/bilibili.py` + `uploader/bilibili_uploader/runtime.py`）读完后的结论：

| | sau 的 B 站路径 | 直接用 biliup |
| --- | --- | --- |
| 底层 | **就是 biliup**：首次运行从 GitHub Release 下载二进制，再 `biliup -u <cookie> upload ...` | 同一个二进制 |
| 通信方式 | 纯 HTTP（无浏览器） | 纯 HTTP（无浏览器） |
| 暴露的参数 | 仅 `--title --desc --tid --tag --cover --dtime` | 另有 `--copyright/--source`（转载声明）、`--submit`、`--tid-v2`、`--extra-fields`、`--is-only-self`、`--line`、`--limit` 等 |
| 结果回执 | 丢弃 biliup 输出，**拿不到 BV 号** | 可解析输出里的 BV 号（解析规则未经真机验证） |
| 额外依赖 | 需加载整个 sau 导入链（patchright、opencv 等） | 只要一个二进制 |
| 定时 | `--schedule` → `--dtime` 时间戳；biliup 要求**距提交 > 4 小时** | 同 |
| cookie | `-u <文件>`，格式即 biliup 的 cookie | 同一文件，两条路径**可互换** |

结论：稳定性本质相同（同一个二进制），biliup 直连的优势是**参数面更全、能拿 BV 号、更轻**。因此：

* 默认仍是 `domestic.bilibili.backend: sau`（先用一条已有封装跑通）；
* 已提供 `adapters/biliup_adapter.py`（**骨架，未经真实账号验证**），把 `domestic.bilibili.backend` 改成 `biliup` 即切换；推荐你登录验证后改用它，尤其是要标记「转载」或需要 BV 回执时。

## 5. 调度（plan）

* 国内、海外各有自己的黄金时段与时区（`schedule.groups`，默认国内 21:00/12:00/18:30 北京时间；海外 20:00/12:00/17:00 美东），`hours` **按优先级排列**：`--per-day 2` 取前两个；`--per-day` 大于个数时在 09:00–23:00 自动补足。
* 每个 `(platform, account)` 独立排队，第 i 个 job 取第 i 个时段；每时段 ±`--jitter-min` 分钟随机抖动；同账号两次发布间隔 ≥ `schedule.min_gap_min`（默认 120，可用 `min_gap_min_by_platform` 按平台单独设）。
* 起点不早于 `max(--start, 现在 + 平台 min_lead_min)`；已有 `publish_at` 的 target 默认保留并占用时段。
* `platforms.<平台>.min_lead_min / max_lead_days / title_max` 是**保守的默认值**，不同平台/账号的实际限制会变，请按现行规则改 `config.yaml`。

## 6. 配置

复制 `config.example.yaml` 为 `config.yaml`（不入库），只写要覆盖的键即可；示例文件本身就是内置默认值。

## 7. 测试

```powershell
python -m pytest publish/tests            # 全程使用临时目录与假 meta.json，不访问外网
```

覆盖：plan 的时间分配（黄金时段 / 抖动边界 / 最小间隔 / 时区 / 复现性 / 占位）、meta 校验、日志追加与容错读取、
**dry-run 流程**（用 monkeypatch 强制禁止 socket / subprocess / 浏览器，证明干跑不触网不启进程）、真实流程（假适配器：成功归档、
部分失败重试、`not_implemented`、过期时间、归档不覆盖）、YouTube body/错误翻译/token 失效、国内命令构造与 AI 声明判定、启动器自检。

## 8. 需要你手动完成的事

1. YouTube：按 3.1 创建 OAuth 客户端、放置 `client_secret.json`、对每个账号别名执行 `auth youtube`；（建议）提交 API 合规审核，否则上传会被锁私享。
2. `python -m publish setup-domestic` 安装国内依赖与 chromium。
3. 对每个国内账号执行 `login`（扫码）；B 站必须在真实终端里；抖音若触发短信验证，把验证码写入 `publish/_runtime/sau/verify_code.txt` 或在终端输入。
4. 快手 / B 站（以及小红书的 AI 勾选）发布后到创作中心核对并**手动补勾「内容由AI生成」**。
5. 确认 `domestic.bilibili.tid`（B 站分区 ID，示例值 21 需按分区表核对）。
6. 首次真实发布先用 1 个 job、定时到较远时间试跑，再放量。

## 9. 已知限制

* 国内平台发布依赖页面自动化，平台改版会让上游失效（`doctor` 可发现 patch 失配，但发现不了页面选择器失效）；上游 `login` 的 cookie 也会过期，需重新扫码。
* 国内上传无链接/ID 回执（B 站 biliup 路径除外且待验证）；日志里 `success` 表示「上游 CLI 退出码为 0 并提交成功」，不是「平台审核通过」。
* 国内平台的限制（标题字数、定时窗口）是保守估计，改版后需调整配置。
* 小红书 AI 声明 patch、B 站 biliup 适配器、`containsSyntheticMedia` 的实际生效都**没有用真实账号验证**（无凭证）。
* X 仅占位；本期只发视频，不发图文/文章。
* 国内多个账号/平台串行执行，没有并发。
