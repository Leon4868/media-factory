# novel — 规则怪谈小说 + 高配 Veo AI 漫剧生产线

一稿多吃流水线：
1. **锁死规则表（状态机）** → 防 AI 吃设定；
2. **分集写作** → 产出可直接发番茄/知乎盐选的去 AI 味第一人称悬疑章节；
3. **拆解 Veo 分镜** → 生成 POV 电影级英文 Prompt + 中英旁白 + `epXX_helper.html`（双击一键复制去 Flow 抽卡）；
4. **一键合成双语漫剧** → Veo 片段无缝拼接 + `edge-tts` 悬疑低沉配音 + 底部极简电影白字字幕 → 直接入库 `workspace/03_ready/`，交给 `publish` 定时连载到抖音和 YouTube。

## 常用命令（先执行 `. .\common\env.ps1`）
```powershell
# 1. 初始化设定集
python -m novel init --series midnight_mart --title-zh "午夜便利店守则" --title-en "Midnight Mart Rules" --premise "..." --rules "规则1|规则2|规则3" --truth "隐藏真相" --episodes 10

# 2. 生成分集大纲
python -m novel outline --series midnight_mart

# 3. 写第 1 集小说正文（存 workspace/novels/midnight_mart/chapters/ep01.md）
python -m novel write --series midnight_mart --ep 1

# 4. 拆成 6 个 Veo 8 秒分镜 + Flow 抽卡辅助页
python -m novel storyboard --series midnight_mart --ep 1 --shots 6

# 5. Flow 下载片段放到 workspace/novels/midnight_mart/clips/ep01/ 后，一键合成双语漫剧
python -m novel assemble --series midnight_mart --ep 1

# 6. 离线端到端自测
python -m novel selftest
```

自动复用 `render/config.yaml` 中的免费 Gemini key 与 `gemini-flash-lite-latest` 模型；断网或未配 key 时自动降级为离线模板。
