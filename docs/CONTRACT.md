# Media Factory 数据契约（所有模块必须遵守）

## 目录所有权（禁止跨目录改文件）
| 目录 | 负责模块 |
| --- | --- |
| `radar/` | 爆款雷达（选题发现） |
| `render/` | 成片渲染（去重/字幕/配音/拼接，轨道 E + A 共用） |
| `publish/` | 多平台发布（YouTube API + 国内 social-auto-upload 封装） |
| `trackA/` | 轨道 A：AI 视觉奇观 Prompt 工厂 + Veo 片段入库 |
| `common/` | 共享工具（仅由主 agent 维护，其他模块只读） |
| `vendor/` | 第三方开源项目（git clone 到此，不修改上游源码，需要改用 wrapper） |
| `workspace/` | 流水线数据总线 |

## 数据总线 `workspace/`
```
workspace/
  01_inbox/       # 待加工：candidates.json（雷达输出）、inbox.txt（手动丢链接）、veo_clips/（轨道A原始片段）
  02_processing/  # 中间产物（下载原片、字幕、tts 音频），每个任务一个子目录 <job_id>/
  03_ready/       # 成品：<job_id>/video.mp4 + <job_id>/meta.json
  04_published/   # 已发布归档：<job_id>/ + publish_log.jsonl
```

## candidates.json（雷达 -> 人工勾选 -> 渲染）
数组，每项：
```json
{
  "id": "reddit_abc123",
  "source": "reddit|youtube|bilibili|manual",
  "url": "https://...",
  "title": "原标题",
  "author": "作者/频道",
  "metrics": {"views": 0, "likes": 0, "followers": 0, "ratio": 0.0},
  "duration_sec": 30,
  "published_at": "ISO8601",
  "route": "overseas_to_cn|cn_to_overseas|track_a_inspiration",
  "score": 0.0,
  "selected": false
}
```

## meta.json（渲染 -> 发布）
```json
{
  "job_id": "string",
  "track": "A|E",
  "route": "overseas_to_cn|cn_to_overseas|ai_original",
  "video_path": "video.mp4",
  "cover_path": "cover.jpg",
  "title_en": "", "title_zh": "",
  "desc_en": "", "desc_zh": "",
  "tags_en": [], "tags_zh": [],
  "ai_generated": true,
  "source_url": "",
  "targets": [
    {"platform": "youtube|douyin|xiaohongshu|bilibili|kuaishou|tencent(视频号)|x",
     "account": "账号别名", "lang": "en|zh", "publish_at": "ISO8601 或 null"}
  ]
}
```

## 通用约定
- Python 3.11；每个模块自带 `requirements.txt` 与 `README.md`（中文，含运行示例）。
- 所有配置走模块内 `config.example.yaml`，真实 `config.yaml`/cookie/token 一律不入库（`.gitignore` 已覆盖）。
- 每个模块必须提供可运行 CLI（`python -m <module> --help`）与一个**不依赖外网/不依赖登录的 dry-run/自测模式**。
- 路径用 `pathlib`，兼容 Windows；注释用简体中文。
- 0 额外花费原则：不得引入必须付费的服务；Gemini API 仅可选，且必须有免费/手动降级路径。
