# 爆款雷达（radar）

0 成本发现**可搬运 / 可借鉴**的短视频爆款，输出：

- `workspace/01_inbox/candidates.json`：候选清单（字段遵守 `docs/CONTRACT.md`）
- `workspace/01_inbox/radar.html`：本地选品页（卡片 + 复选框 + 导出，纯前端、无需后端，双击即可打开）
- `workspace/01_inbox/seen.json`：已推荐记录（避免重复推荐）
- `workspace/01_inbox/radar_last_run.json`：上次运行各来源的状态/失败原因

## 安装

```powershell
cd media-factory
pip install -r radar/requirements.txt      # requests / PyYAML / yt-dlp / pytest
copy radar\config.example.yaml radar\config.yaml   # 可选；config.yaml 已被 .gitignore 忽略
```

> 注意：任务说明称 yt-dlp 已装，但开发机上实际没有，已用 `pip install yt-dlp` 补装（版本 2026.12.06）。

## 用法

> 所有命令在 `media-factory/` 目录下执行；`--config/--workspace/-v` 是全局参数，要写在 `run/render` 之前。

```powershell
# 无网络自测：用内置样例（走真实解析器）生成 candidates.json + radar.html，不写 seen.json
python -m radar run --offline-sample        # 等价于 --dry-run

# 线上运行（默认四个来源）
python -m radar run
python -m radar run --sources reddit,youtube,bilibili,manual --limit 30
python -m radar run --sources manual        # 只处理 inbox.txt
python -m radar run --include-seen          # 不过滤已推荐过的
python -m radar -v run                      # 调试日志

# 仅用现有 candidates.json 重新生成 html
python -m radar render

# 测试（不访问外网）
python -m pytest radar -q
```

退出码：所有启用来源都失败时返回 1；任一来源成功即 0。单个来源/频道/板块失败不会影响其他来源，原因打印在终端并写入 `radar_last_run.json`。

### 选品页 radar.html

- 卡片：封面 / 标题（点击新标签打开原视频）/ 播放粉丝比 / 播放 / 赞 / 粉丝 / 时长 / 发布时间 / 来源 / 路由 / 分数；按来源、路由筛选，按分数/比值/播放/时间排序。
- 勾选（manual 来源默认已勾选）后：
  - **导出 selected JSON**：下载 `selected.json`（仅勾选项，`selected:true`，格式同 candidates.json）
  - **复制 URL 清单**：每行一个 URL
  - **导出全部(含勾选状态)**：下载 `candidates.json`，可直接覆盖 `workspace/01_inbox/candidates.json` 交给渲染模块
- 浏览器无法直接写本地文件，所以导出的文件需要自己保存/覆盖到 `workspace/01_inbox/`。

### 手动来源 inbox.txt

在 `workspace/01_inbox/inbox.txt` 每行放一个 URL，`#` 开头为注释（样例见 [inbox.example.txt](inbox.example.txt)）。雷达会调用
`python -m yt_dlp --dump-json --skip-download` 取元信息，生成 `source=manual`、`selected=true` 的候选。

- manual 不受 `limit`、`seen`、时长/时效硬过滤约束（你明确指定的就一定会出现）。
- route 按域名推断：bilibili/抖音/小红书/快手/微博等 → `cn_to_overseas`，其余 → `overseas_to_cn`。
- yt-dlp 失败时仍会保留一条无元信息候选（`tags` 含 `no_meta`，标题=URL），方便手动勾选。
- YouTube 可能提示 “Sign in to confirm you're not a bot”：这是 YouTube 对该网络的反爬要求，请自行在 `manual.ytdlp_args` 里提供 cookies（如 `["--cookies-from-browser","chrome"]`），雷达不会代为绕过。

## 数据源

| 来源 | 方式 | route | 说明 |
| --- | --- | --- | --- |
| Reddit | `r/<sub>/top.json?t=week` | `overseas_to_cn`，并带 `track_a_inspiration` 标签 | 带 UA、按主机限速、重试；只留视频帖（`is_video` / v.redd.it / YouTube / 直链视频 / crosspost 视频）；点赞阈值 `min_ups` 可配；默认跳过 NSFW。Reddit 不给播放量：`views=0`，`followers`=子版块订阅数，`ratio`=（点赞×`proxy_views_per_upvote`）/订阅数（估算，`ratio_basis=reddit_proxy`）。可选填免费应用凭据 `reddit.oauth`，改走 `oauth.reddit.com`（**未实测**）。 |
| YouTube RSS | `feeds/videos.xml?playlist_id=UUSH<频道ID去UC>`（或 `channel_id=`），遇 403/404 降级公开频道页 | `overseas_to_cn`（`ai`/`track_a` 频道带 `track_a_inspiration` 标签） | 零配额。RSS 带播放/点赞但无时长/粉丝；遇 403 限频自动降级公开频道页 `/shorts`（或 `/videos`），连续 3 次 403 则熔断保护。`ratio` = 播放 / 频道近期视频中位数（`ratio_basis=channel_median`）。 |
| YouTube API | Data API v3 `search`（近 7 天 short）+ `videos` + `channels` | `overseas_to_cn` | 仅当 `youtube.api.api_key` 与 `keywords` 都填写时启用；`ratio`=播放/订阅数。每个关键词的 search 消耗约 100 配额单位（日配额 1 万）。**未用真实 key 实测**，仅解析逻辑有单测。 |
| Bilibili | 对标 UP 主投稿 + 关键词赛道搜索（wbi）+ 热门榜 + 全站排行 + 每周必看 + 入站必刷 | `cn_to_overseas` | 筛 10~60 秒；对标 UP 主首选 `x/space/wbi/arc/search`，遇 `-352`/412 降级公开列表 `x/series/recArchivesByKeywords`；支持分区/关键词黑名单过滤掉游戏/cos/新闻噪音。 |
| manual | `inbox.txt` + yt-dlp | 按域名 | 见上。 |

### Bilibili 接口说明（会变动）

均为非官方公开接口，已做容错：`code != 0`、字段缺失、单条解析异常都只跳过该项并记录原因。2026-12 实测要点：

- 对非浏览器 UA 会返回 `-352`（风控），因此默认用通用浏览器 UA（`bilibili.user_agent` 可改），并且默认对 `bilibili.com`/`hdslb.com`/`biliapi.net` 走直连（`http.proxy_rules`）。雷达只做低频读取，不处理验证码/登录态或伪造设备指纹，遇到风控就降级或如实记录。
- **未登录时分区 `ranking/v2`（如动物圈）返回约 620 天前陈旧数据**，默认仅保留 `rid=0`（全站）；`popular/precious`（入站必刷）多为历年经典也会被 `max_age_days=30` 滤除；通过**21 个活跃强视觉弱口播 UP 主投稿 + 关键词赛道搜索（`wbi/search/type`）+ 近 3 期每周必看 + 分区去噪热门榜**大幅提升产出，且实测单次产出 80+ 条。

## 打分

`score = 100 × Σ(权重ᵢ × 分项ᵢ) / Σ权重`，分项均在 [0,1]，权重/曲线/上限全部在 `config.example.yaml` 的 `scoring` 段：

| 分项 | 默认权重 | 算法 |
| --- | --- | --- |
| ratio 播放/粉丝比 | 0.40 | `log10(1+ratio)/log10(1+cap)`，cap 按口径取（粉丝 10、频道中位 5、Reddit 估算 0.3）；无 ratio 时用播放量对数 |
| freshness 时效 | 0.20 | 分段线性：<3 天 0.6~0.85（未经验证）、**7~30 天满分**、之后衰减（90 天 0.3） |
| duration 时长 | 0.20 | **10~50 秒满分**，5s 以下/90s 以上递减；时长未知记 0.6 |
| engagement 互动率 | 0.20 | `(点赞+评论)/播放 ÷ 0.08`；Reddit 无播放量时用 `评论/点赞 ÷ 0.1` |

注意：不同来源的 ratio 口径不同（粉丝 / 频道中位 / 估算），分数用于**同来源内排序**更可靠，跨来源比较仅供参考。

## 去重

- 同一次运行内按 `id` 与归一化 URL 去重（youtu.be / shorts / watch?v= 视为同一条；去 www/m、跟踪参数、片段），保留分数高者。
- `seen.json` 记录每次输出过的候选（`id/url/title/first_seen`），下次运行跳过。`--include-seen` 忽略、`--no-seen-update` 不写入；`--offline-sample` 不读不写；manual 不受影响。想重新推荐某条，从 `seen.json` 删掉即可。

## candidates.json 扩展字段

契约字段之外，向后兼容地多了：`metrics.comments`、`thumbnail`、`tags`、`ratio_basis`。下游可忽略。

## 实测结果（2026-12-12，Windows，海外走系统代理 / B站直连）

| 来源 | 结果 |
| --- | --- |
| Reddit | **失败**：6 个板块在 `www.reddit.com` 与 `old.reddit.com` 均返回 **HTTP 403**，未做任何绕过；本地 `config.yaml` 默认关闭。 |
| YouTube | **成功（39 个对标频道）**：正式运行经 RSS 抓取原始 **82 条**（筛选后 31 条进入 Top 60，含 13 条 `track_a_inspiration`）；若 RSS 遇 Google 403 限频可自动降级为公开频道页抓取并经单测与在线验证。 |
| YouTube API | **未测**（无 key）。 |
| Bilibili | **成功（21 个对标 UP + 搜索 + 榜单）**：`space/wbi` 返回 `-352` 后自动降级为 `recArchivesByKeywords`（18/21 个 UP 成功，3 个遇 412 跳过），配合 `wbi/search/type` 与去噪热门榜抓取原始 **84 条**（筛选后 29 条进入 Top 60）。`入站必刷` 因均为多年老视频在 30 天窗口下被过滤。 |
| manual / yt-dlp | Bilibili URL **成功**；YouTube URL 提示 `Sign in to confirm you're not a bot` 时降级为无元信息候选。 |
| 离线样例 / pytest | `python -m pytest radar -q` **64 项全部通过**（不访问外网）。 |

## 已知限制

- Reddit 匿名访问可能被 403（见上）；Reddit 无播放量，ratio 为估算。
- YouTube RSS 无时长/粉丝，ratio 是“相对频道常态”的口径；`shorts_only` 依赖 `UUSH` 播放列表约定，若 YouTube 变更会失效（可设 `shorts_only: false` 改用 `channel_id`）。
- Bilibili 接口无官方保证，且匿名排行榜数据陈旧；封面图/接口随时可能风控。
- 选品页封面为远程图片（已设 `no-referrer`），部分站点可能防盗链而显示占位图。
- 评分权重为经验值，建议拿到真实数据后再调。
- 只做发现与选品，不下载视频（下载/渲染由 render 模块负责）。

## 目录结构

```
radar/
  __main__.py / cli.py   CLI（run / render）
  config.py              配置加载（config.yaml > config.example.yaml）
  net.py                 HTTP：UA、限速、重试
  sources/               reddit / youtube / bilibili / manual
  scoring.py             打分与硬过滤
  dedup.py               去重与 seen.json
  pipeline.py            拉取→过滤→打分→去重→截断
  render.py              HTML 选品页生成
  samples.py             离线样例（原始响应结构，经真实解析器处理）
  seeds/                 人工参考种子清单（如抖音/小红书对标账号 cn_social.md）
  tests/                 pytest 单测
```
