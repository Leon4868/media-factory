# trackA · AI 视觉奇观 Prompt 工厂 + Veo 片段入库

目标赛道：纯 AI 视觉奇观 / 脑洞短片 / 萌宠拟人（不露脸、无台词或极少台词、全球通吃，适合 YouTube Shorts 与国内平台）。

**0 额外花费原则**：Veo 视频在 **Flow 网页端**（Google AI Ultra 订阅内）手动/半自动生成，本模块只做
**Prompt 批产 → 片段入库 → 交接给 render**。不调用任何付费 API；Gemini 仅为可选（免费层，失败自动降级为本地模板）。

```
niches.yaml ──gen──▶ veo_prompts/<batch>.md|.json|_helper.html ──(你在 Flow 里生成并下载 mp4)──▶
  ingest ──▶ veo_clips/<batch>/<idea_id>/idea_XX_shot_N.mp4 + plan.json ──handoff──▶ python -m render concat ...
```

## 安装

```powershell
cd E:\media-factory
pip install -r trackA\requirements.txt      # 只有 pyyaml（+pytest 测试用），Python 3.11
```

所有命令都在 `media-factory` 根目录执行。

## 命令速查

| 命令 | 作用 |
| --- | --- |
| `python -m trackA niches` | 列出 10 个细分方向及词库规模 |
| `python -m trackA gen --niche <名> --count 20 --out workspace/01_inbox/veo_prompts/<batch>.md` | 批产分镜 Prompt 包（同时产出 `.json` 与 `<batch>_helper.html`） |
| `python -m trackA ingest --batch <batch> --clips-dir <下载目录>` | 把下载的 mp4 匹配、归档并生成 `plan.json` |
| `python -m trackA handoff --batch <batch> [--execute]` | 为每个 idea 生成/执行 `python -m render concat ...` |
| `python -m trackA selftest` | 离线自测（临时目录，不碰真实 workspace） |
| `python -m pytest trackA/tests -q` | 单元测试 |

### 1. gen：批产 Prompt 包

```powershell
python -m trackA gen --niche cozy_pets --count 20 --seed 7 --out workspace/01_inbox/veo_prompts/pets_1211.md
python -m trackA gen --niche mix --count 30 --shots 4 --out workspace/01_inbox/veo_prompts/mix_a.md   # 混合全部方向
python -m trackA gen --niche auto --count 10 --from-candidates --out workspace/01_inbox/veo_prompts/insp_1.md
```

- `--niche`：方向 id / 中文名 / 前缀（如 `deep`），或 `mix`（轮流用全部方向）、`auto`（按灵感种子关键词自动匹配方向）。
- `--seed`：相同 seed + 参数 ⇒ 输出完全一致；不给则随机并写入包内（`seed` 字段），可据此复现。
- `--shots 3|4|5`：固定每个 idea 的镜头数，不给则每个 idea 随机 3~5。
  镜头分工：3=hook/twist/payoff；4=+build；5=+escalate。**同一 idea 的所有镜头都以完全相同的“一致性前缀”开头**（主体+场景+风格，见包内 `prefix`）。
- `--from-candidates [路径]`：读取 `workspace/01_inbox/candidates.json`（雷达输出）里
  `route=track_a_inspiration` **或** 已勾选且 url/作者含 `aivideo` 的 reddit 条目，用其标题/描述作为灵感种子
  （已勾选优先，其次按 score）。模板模式下种子用于**关键词偏置选词**并在包里记录 `inspiration`；Gemini 模式下直接喂给模型。
  没有符合条件的条目时会提示并回退为纯随机。
- `--llm auto|off|gemini`：见下文“可选 Gemini”。

输出每个 idea 含：3~5 条镜头 prompt、建议配乐风格（`bgm`）、中英标题、中英描述、中英标签、灵感来源。

### 2. 细分方向（`niches.yaml`）

| id | 方向 | 一句话钩子 |
| --- | --- | --- |
| `micro_asmr` | 微观世界解压 | 一滴水激活整个微观世界，可循环 |
| `animal_workers` | 动物拟人打工/做饭 | 最慵懒的动物 × 最高压的职业 |
| `deep_sea_giants` | 深海巨物奇观 | 小参照物 + 巨物缓缓入画，“那块岩石睁眼了” |
| `impossible_cut` | 物理反差/不可能材质切割 | 看起来是玻璃/石头，切开是果冻/岩浆 |
| `miniature_world` | 迷你世界 | 面包上的小镇 + 巨物入侵 |
| `extreme_weather` | 极端天气奇观 | 萤火虫龙卷风、云海海啸（务必标 AI） |
| `food_anthro` | 食物拟人 | 黏土定格风，饺子泡温泉 |
| `cozy_pets` | 治愈猫狗 | 雨天窗台 + 小动物类人小动作 |
| `surreal_scale` | 超现实巨物入城 | 天空鲸鱼飘过早高峰 |
| `gravity_fluid` | 反重力流体/物理反差 | 水往上流、液态金属爬墙，完美循环 |

每个方向都含：爆款钩子公式、画面要素、镜头语言、Veo 友好提示词模板（英文，单段 8 秒内、竖屏 9:16、含镜头/光线/材质/原生音效）、
一致性技巧、中英标题模板、风险点（版权/平台 AI 政策）。想扩充词库：直接在 `niches.yaml` 的 `lexicon` 里加条目即可（`python -m pytest trackA/tests` 会遍历所有组合校验模板无遗漏）。

### 3. Flow 批量辅助页 `*_helper.html`

`gen` 会在 Prompt 包旁生成 `<batch>_helper.html`（数据已内嵌），**双击用浏览器打开**即可：

- 逐条显示 prompt，**一键复制**（`C`）、**复制+标记已生成+跳下一条**（`Enter`）、勾选已生成（`X`）、上下条（`←/→`）、跳到下一条未完成（`N`）；
- 显示该镜头下载后应使用的文件名（如 `idea_03_shot_2.mp4`），可一键复制；
- 进度存在浏览器 `localStorage`（按批次名区分），可导出/导入进度 JSON；
- 也可用模板 `trackA/flow_batch_helper.html` 单独打开，点“加载 prompt 包”选 `.json`/`.md`，或粘贴文本。

### 4. ingest / handoff

```powershell
python -m trackA ingest --batch pets_1211 --clips-dir "$HOME\Downloads\flow"
python -m trackA handoff --batch pets_1211            # 仅打印（dry-run），并写出 handoff_commands.ps1
python -m trackA handoff --batch pets_1211 --execute  # render 可用时才真正执行
```

匹配规则（优先级从高到低）：

1. **文件名约定**：`idea_03_shot_2.mp4`（大小写、`-`/`_`/空格、`idea3_s2`、浏览器自动追加的 ` (1)` 都能识别）。
2. **按修改时间顺序兜底**：未命名文件按“修改时间 → 文件名”排序，依次填入尚未有片段的槽位（idea 序、镜头序）。
   因此如果你严格按 prompt 顺序生成/下载，不改名也能对上；但并发生成时下载顺序可能乱，**推荐改名**。
3. 同一槽位多个文件 ⇒ 取最新，旧的忽略；多余文件不处理并列出；`--no-fallback` 关闭兜底；`--dry-run` 只预览。
4. 默认**复制**（保留你的下载目录）；`--move` 移动；已入库的镜头默认不覆盖（`--force` 覆盖）；可分多天陆续 ingest（自动补齐空位）。

归档到 `workspace/01_inbox/veo_clips/<batch>/<idea_id>/idea_XX_shot_N.mp4`，并生成 `plan.json`：
每个 idea 的片段顺序、`job_id`（`A_<batch>_<idea_id>`）、中英标题/描述/标签、BGM 风格、状态（complete/partial/empty）。
每个 idea 目录另有 `meta_hint.json`（字段与契约 `meta.json` 兼容的草稿，`ai_generated=true`，供 render/publish 参考；不会替代 render 产出的 `meta.json`）。

`handoff` 生成的命令（与 render 约定一致）：

```
python -m render concat --clips <f1> <f2> ... --job-id A_<batch>_<idea_id> --track A --route ai_original --title-en '..' --title-zh '..'
```

- 默认只处理镜头齐全（complete）的 idea；`--allow-partial` 包含不全的；`--only idea_01 idea_03` 指定。
- `--execute` 仅当 `render/__main__.py` 存在才会执行，否则自动降级为 dry-run（不会改动 render 目录）。
- 标签/描述/BGM 不在 render 命令里，位于 `plan.json`/`meta_hint.json`，由后续流程读取。

### 5. 可选 Gemini（免费层）

在 `trackA/config.yaml`（由 `config.example.yaml` 复制）填 `GEMINI_API_KEY`（或设环境变量）并 `pip install google-genai` 后，`gen` 会按 niche 分块（每次 5 个 idea）请求 Gemini 构思；
结果会校验（镜头数 3~5、prompt 长度、标题齐全），**任何失败/限速/校验不过 ⇒ 对应 idea 自动用本地模板补齐**，包头 `mode` 为 `gemini|mixed|template`。
⚠️ AI Ultra 订阅 ≠ Gemini API 额度；API 可能按量计费，请在 AI Studio 确认你的 key 处于免费层。不放心就保持 `--llm off`（默认没 key 就不会调用）。

### 6. 可选 Playwright 辅助（默认关闭，不推荐）

`trackA/flow_playwright_assist.py` 是骨架：复用**专用**浏览器 profile，把 prompt 粘贴进 Flow 输入框（默认不点生成）。
**风险**：自动化操作 Google 网页服务可能违反其服务条款，存在账号限流/封禁风险；脚本强制最小间隔 45 秒、默认一次只处理 5 条；选择器需要你按当前 Flow 页面调整。
启用需同时：`config.yaml` 里 `playwright.enabled: true` + 命令行 `--i-understand-tos`。**优先用 HTML 辅助页**。

## 每天 15 分钟摸鱼操作 SOP

1. **（1 分钟）出题**：`python -m trackA gen --niche mix --count 10 --out workspace/01_inbox/veo_prompts/d1211.md`
   （想蹭热点：先跑雷达并勾选/标记灵感，再加 `--from-candidates`）。
2. **（8 分钟）Flow 里排队**：双击 `d1211_helper.html`，打开 Flow 项目，比例设为 **9:16**，模型/时长选你订阅里可用的项（以你的 Flow 界面为准）。
   在辅助页按 `Enter`：复制 → 粘贴到 Flow 输入框 → 点生成 → 回辅助页再按 `Enter`（自动记“已生成”并跳下一条）。
   一次尽量把当天要用的条目都排进队列（Flow 支持连续提交多条，是否有并发/排队上限以界面提示为准），然后去做别的事。
   建议先只跑每个 idea 的 `hook` 镜头，挑出效果好的 idea 再补其余镜头，**省额度**。
3. **（4 分钟）下载并命名**：生成完后逐个下载 mp4，**改名为辅助页显示的文件名**（如 `idea_03_shot_2.mp4`），放到同一个下载目录（如 `Downloads\flow`）。
   懒得改名？只要按顺序下载，ingest 会按修改时间兜底，但先 `--dry-run` 核对。
4. **（1 分钟）入库**：`python -m trackA ingest --batch d1211 --clips-dir "$HOME\Downloads\flow" --dry-run`，确认无误去掉 `--dry-run`。
5. **（1 分钟）交接**：`python -m trackA handoff --batch d1211`，复制命令（或 render 就绪后加 `--execute`）交给 render 拼接配乐、加字幕，之后进入发布流程。

## 关于 Veo / Flow 额度的务实建议

- **具体额度、每日/每月可生成条数、是否含 Veo Fast/Quality、是否带水印，随订阅档位和 Google 政策变化，请你在订阅页面/Flow 界面里核实**，本模块不假设任何数字。
- 省额度：每个 idea 先只跑 `hook` 镜头（最影响留存），满意再补；`gen` 多产一些 idea，**人工挑 20%** 去生成；
  同一 prompt 不要反复重抽，改 `camera`/`beat` 再试；优先用快速/低消耗模型试错，满意再用高质量模型出终版（以界面可选项为准）。
- 额度快用完前，把当天剩余额度留给**已验证的方向**（数据好的 niche）；新方向每次只试 3~5 条。
- 3 镜头 idea（hook/twist/payoff）成本最低；`--shots 3` 起步。
- 内容合规：写实类内容必须标注 AI 生成；使用 Veo 原生音效时注意最终配乐的版权（用免版税音乐）；批量模板化账号要人工加差异化，避免“重复/批量内容”限流。

## 已知限制

- Veo 对复杂多物体/手部/文字的稳定性有限；一致性前缀只能**降低**镜头间角色漂移，不能保证完全一致，建议配合 Flow 的参考图/首尾帧功能（界面名称以实际为准）。
- 词库组合数有限（单方向约 28~48 种主体×场景组合）；同一批 count 超过组合数时会提示重复，建议扩充 `niches.yaml` 或开启 Gemini。
- 按修改时间兜底匹配依赖下载顺序与生成顺序一致；并发生成时请改名。
- `handoff --execute` 依赖 render 模块（另一 agent 开发）；未就绪时仅 dry-run。参数以 CONTRACT 约定为准，若 render 最终接口有调整需同步 `handoff.py`。
- 模板中的“爆款钩子”基于公开的短视频常见套路整理，**不构成效果保证**，请以自己账号数据为准迭代。
- Gemini 默认模型名为 `gemini-2.5-flash`，Google 更新后可能需在 config 里改名。
