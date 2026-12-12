# Media Factory — 自动化自媒体内容工厂

基于本地 Windows + Python 3.11 的全链路不露脸（Faceless）自媒体自动化工作室，零额外付费，支持国内外一鱼多吃（YouTube Shorts + 抖音 / 小红书 / 微信视频号 / 快手 / B 站）。

## 核心模块
- `console/`：本地 Web 控制台（`aiohttp` + 原生前端，端口 `127.0.0.1:8787`，一键预览、编辑与调度）
- `radar/`：爆款雷达（YouTube 频道 RSS / B 站 UP 主与热榜 / 手动投料，按播粉比打分并生成选品页）
- `trackA/`：轨道 A 纯 AI 视觉奇观（10 个细分赛道词库、Veo 提示词批产、Flow 抽卡辅助页、片段入库）
- `novel/`：规则怪谈小说写作 + 高配 Veo AI 漫剧生产线（规则状态机防吃设定、去 AI 味正文、POV 分镜与双语合成）
- `render/`：FFmpeg 成片渲染引擎（去重滤镜、极简电影感字幕、免费 `edge-tts` 配音、Gemini 免费层定制文案）
- `publish/`：多平台统一发布器（YouTube Data API v3 官方定时发布 + 国内 `social-auto-upload` 封装，支持 dry-run 与二次确认）
- `assets/brand/`：频道品牌视觉资产（Dreamlet Verse 头像与横幅）

## 快速启动
```powershell
cd E:\media-factory
. .\common\env.ps1

# 启动本地 Web 控制台（或直接双击 start_console.bat）
python -m console
```

更多详细说明见：
- [docs/QUICKSTART.md](docs/QUICKSTART.md) — 上手与日常操作指南
- [docs/CONTRACT.md](docs/CONTRACT.md) — 各模块目录所有权与数据契约
- [console/README.md](console/README.md) — Web 控制台说明与安全机制

## 安全约定
所有真实 `config.yaml`、API Key、OAuth `client_secret.json` / `token_*.json`、各平台 Cookie、虚拟环境与大体积视频均已被 `.gitignore` 严格忽略，部署到新机器时请从各模块 `config.example.yaml` 复制配置并重新完成本地授权。
