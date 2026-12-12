# Media Factory 上手指南

不露脸 / 0 额外花费 / 一鱼多吃：海外（YouTube Shorts）+ 国内（抖音、小红书、视频号、快手、B站）。

## 每次开终端先执行
```powershell
cd E:\media-factory
. .\common\env.ps1      # 让 ffmpeg/ffprobe 进入当前会话 PATH
```

## 一次性准备（约 30~60 分钟，只做一次）
1. `pip install -r radar/requirements.txt -r render/requirements.txt -r publish/requirements.txt -r trackA/requirements.txt`
2. **YouTube**：Google Cloud Console 启用 YouTube Data API v3 → 创建「桌面应用」OAuth 客户端 → JSON 放到 `publish/cookies/youtube/client_secret.json` → `python -m publish auth youtube --account <别名>`
3. **国内平台**：`python -m publish setup-domestic`，然后对每个账号 `python -m publish login <douyin|xiaohongshu|kuaishou|tencent|bilibili> --account <别名>` 扫码
4. 可选：Reddit 免费 OAuth 凭据（本机直连 Reddit 被 403，见 `radar/README.md`）；Gemini API key（仅用于文案/Prompt 增强，不填也能跑）
5. 可选：往 `render/assets/bgm/` 放几首无版权 BGM

## 日常流程
| 步骤 | 命令 | 耗时 |
| --- | --- | --- |
| 1. 找爆款 | `python -m radar run` → 打开 `workspace/01_inbox/radar.html` 勾选；随手链接丢进 `workspace/01_inbox/inbox.txt` | 2 分钟 |
| 2a. 轨道 E 成片 | `python -m render from-candidates`（或 `render run --input <url\|file> --track E --route cn_to_overseas`） | 后台跑 |
| 2b. 轨道 A 提示词 | `python -m trackA gen --niche mix --count 20 --out workspace/01_inbox/veo_prompts/b1.md` → 用 `b1_helper.html` 在 Flow 逐条生成 | 10 分钟 |
| 2c. 轨道 A 入库拼接 | `python -m trackA ingest --batch b1 --clips-dir <下载目录>` → `python -m trackA handoff --batch b1 --execute` | 3 分钟 |
| 3. 抽检 | 看 `workspace/03_ready/<job>/video.mp4` 和 `meta.json` | 3 分钟 |
| 4. 排期 | `python -m publish plan --ready workspace/03_ready --start "<周六中午>" --per-day 3 --jitter-min 30` | 1 分钟 |
| 5. 发布 | `python -m publish run --dry-run` 确认 → `python -m publish run` | 后台 |
| 6. 看状态 | `python -m publish status` | 10 秒 |

周五下班前把周末内容排好期，周末不用开电脑。

## 路由规则
- 国内爆款 → 英文版发 YouTube（`cn_to_overseas`）
- 海外爆款 → 中文版发国内平台（`overseas_to_cn`）
- 纯 AI 原创（轨道 A）→ 两边都发，`ai_generated=true`
- 同一平台上，A 轨道和 E 轨道用不同账号，不要混发。

## 已知坑（务必看）
- **YouTube**：OAuth 同意屏幕处于「测试」状态时 refresh token 7 天过期；未过 API 合规审核的项目，上传会被锁成私享。
- **国内**：靠页面自动化，平台改版会失效；快手、B站没有 AI 声明能力，发布后要手动补勾；小红书 AI 勾选未经真实账号验证。
- **版权**：E 轨道搬运有版权和平台判定风险，去重不保证过审，优先选授权/素材来源明确的内容，别站内互搬。
- **AI 内容**：写实类（极端天气、巨物入城）必须标注 AI 生成。
- **TikTok**：当前未做，之后需要住宅 IP。

## 模块文档
- [radar/README.md](../radar/README.md) 爆款雷达
- [render/README.md](../render/README.md) 成片渲染
- [trackA/README.md](../trackA/README.md) 轨道 A Prompt 工厂
- [publish/README.md](../publish/README.md) 发布器
- [docs/CONTRACT.md](CONTRACT.md) 数据契约
