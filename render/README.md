# render — 成片渲染引擎（轨道 E + A 共用）

输入一个视频（本地文件 / URL / 多段 Veo 片段），输出 9:16 成片到 `workspace/03_ready/<job_id>/`：
`video.mp4`（1080x1920）+ `cover.jpg` + `meta.json`（严格符合 `docs/CONTRACT.md`）。
中间产物（下载原片、`subs.ass`、`tts.mp3`、`render_info.json`、`copy.json`）在 `workspace/02_processing/<job_id>/`。

## 处理流程

```
源视频(URL→yt-dlp) → [whisper 转写,可选] → copywriter(文案/翻译) → [edge-tts,可选]
  → 生成 ASS(顶部 Hook 大字报 + 底部动态字幕)
  → FFmpeg 一遍成片：去/改水印 → 镜像(可选) → 微缩放裁切 → 变速 → 竖屏(背景模糊填充)
                   → eq/hue 色彩微调 → 烧录 ASS → 音频(原声/BGM/TTS ducking 混音)
                   → libx264/aac 重编码 + 元数据清洗(-map_metadata -1, bitexact)
  → cover.jpg(取已带 Hook 的帧) → meta.json
```

- **去重参数可复现**：同一 `job_id`（或 `--seed`）得到完全相同的随机参数，记录在 `02_processing/<job_id>/render_info.json`。
- **竖屏**：非 9:16 素材 = 前景居中 + 背景缩放高斯模糊；接近 9:16 直接填充裁切。
- **字体**：默认「微软雅黑」(`C:/Windows/Fonts`)，中英文都能显示，可在 `config.yaml` 的 `fonts` 修改。
- **弱口播/无口播**（轨道 E 主力）：默认仅 Hook + BGM（有 `assets/bgm/*` 才加）；可选 `--tts` 加解说。
- **copywriter**：默认规则模板（0 成本）；配置 `copywriter.gemini.api_key` 或环境变量 `GEMINI_API_KEY` 后自动用 Gemini（REST，无需 SDK），任何失败自动降级为规则模板。
- **meta.targets**：`cn_to_overseas`→youtube(en)；`overseas_to_cn`→douyin/xiaohongshu/bilibili/kuaishou/tencent(zh)；`ai_original`→全部；`publish_at` 恒为 null。轨道 A `ai_generated=true`，简介中自动附 AI 生成声明。

## 安装与运行

```powershell
cd E:\media-factory
pip install -r render/requirements.txt
copy render\config.example.yaml render\config.yaml   # 可选
```

ffmpeg 查找顺序：`config.ffmpeg_path` → 环境变量 `FFMPEG_PATH` → PATH → WinGet 目录 → `imageio-ffmpeg`（降级）。
没有 `ffprobe` 时自动改用解析 `ffmpeg -i` 输出，不影响功能。

```powershell
# 自测（lavfi 生成测试视频，完全离线）
python -m render selftest [--keep] [--tts]

# 单个视频（本地文件或 URL）
python -m render run --input https://... --track E --route cn_to_overseas --job-id demo1
python -m render run --input D:\clip.mp4 --route overseas_to_cn --title "原标题" --hook "看到最后你会惊了" --tts

# 批量：处理 candidates.json 里 selected=true 的项（已有成品跳过，--force 重做）
python -m render from-candidates [--candidates workspace/01_inbox/candidates.json]

# 轨道 A：拼接多段 Veo 片段（目录内自然序，或显式文件顺序），再走 Hook/字幕/去重
python -m render concat --clips workspace/01_inbox/veo_clips --xfade 0.5 --job-id veo001 --hook "AI 做的？！"
```

常用开关：`--seed N` `--tts` `--whisper` `--mirror` `--no-dedupe` `--copywriter rule|gemini` `--workspace DIR` `--config FILE`。

## 配置要点（`config.example.yaml`）

| 配置 | 说明 |
| --- | --- |
| `dedupe.zoom/speed/brightness/...` | 随机区间；`mirror: never/always/random` |
| `dedupe.watermark_regions` | 水印区域（占画面比例）`mode: blur/cover/delogo`，可多个 |
| `hook.* / subtitle.*` | 字号、边距、折行字数、Hook 显示时长（0=全程） |
| `whisper.enabled` | 启用 faster-whisper（需 `pip install faster-whisper`，首次下载模型）；缺依赖/缺模型 → 视为无口播，仅记录 note |
| `tts.enabled` / `tts.voices` | edge-tts，en: `en-US-AriaNeural`，zh: `zh-CN-XiaoxiaoNeural`；失败降级为无配音 |
| `mix.*` | 原声/BGM/TTS 音量；有 TTS 时原声+BGM 还会被 sidechain ducking |
| `assets.bgm_dir` | 默认 `render/assets/bgm/`，放任意音频，随机取一首循环；为空则跳过 |

## 测试

```powershell
python -m pytest render/tests -q
```
覆盖：参数可复现、水印/滤镜图、ASS、文案降级（含 Gemini 失败回退）、meta 契约、横屏+BGM+水印端到端、竖屏无音轨、元数据清洗、轨道 A 拼接+xfade、from-candidates、TTS（联网真跑/离线验证降级）、完整 selftest。

## 已知限制

- 配音为整段单轨 TTS（从 0 秒开始，超长则自动加速重合成一次，仍超长则截断），不与原视频口播逐句对齐；"强口播翻译配音"效果有限。
- 规则模板无法真正翻译：另一语言侧文案为通用模板（Hook/标题/标签），建议配置 Gemini 获得质量文案。
- 去重只改变画面/音频指纹与元数据，不保证绕过各平台的相似度检测；搬运内容请自行确认版权与平台规则。
- 水印区域需手动配置坐标，不做自动水印检测。
- xfade 要求每段 ≥ 2×转场秒数，否则自动降级为硬切。
