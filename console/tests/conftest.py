"""离线自动化测试公共夹具（Fixture）：构造完全隔离的临时 workspace 与 assets，绝不触碰真实工作区。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from console.config import ConsoleConfig, load_console_config

REPO_ROOT = Path(__file__).resolve().parents[2]


def _find_ffmpeg_exe() -> Path | None:
    """定位项目自带或系统 PATH 中的 ffmpeg 可执行文件。"""
    vendor_exe = REPO_ROOT / "vendor" / "ffmpeg" / "bin" / "ffmpeg.EXE"
    if vendor_exe.is_file():
        return vendor_exe
    vendor_exe_lower = REPO_ROOT / "vendor" / "ffmpeg" / "bin" / "ffmpeg.exe"
    if vendor_exe_lower.is_file():
        return vendor_exe_lower
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _build_media_samples() -> tuple[bytes, bytes, bytes]:
    """生成真实有效的测试用 MP4 / JPG / PNG 字节（优先调用 ffmpeg，无环境时回退合法最小字节）。"""
    # 合法最小 PNG（1x1 像素）
    min_png = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    # 合法最小 JPEG（EOI 完整）
    min_jpg = (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
        b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
        b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00"
        b"\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01"
        b"\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05"
        b"\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xfb\xd3\xff\xd9"
    )
    # 合法最小 MP4 ftyp + mdat 字节兜底
    fallback_mp4 = (
        b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        b"\x00\x00\x00\x20mdat" + (b"\x00" * 24)
    )

    ffmpeg = _find_ffmpeg_exe()
    if ffmpeg is None:
        return fallback_mp4, min_jpg, min_png

    with tempfile.TemporaryDirectory() as tmpd:
        td = Path(tmpd)
        mp4_path = td / "sample.mp4"
        jpg_path = td / "sample.jpg"
        try:
            res_v = subprocess.run(
                [
                    str(ffmpeg),
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=0x151a24:s=64x112:d=0.2:r=10",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(mp4_path),
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
            res_i = subprocess.run(
                [
                    str(ffmpeg),
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=0x3b82f6:s=64x64:d=0.1",
                    "-frames:v",
                    "1",
                    str(jpg_path),
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
            mp4_bytes = mp4_path.read_bytes() if res_v.returncode == 0 and mp4_path.is_file() else fallback_mp4
            jpg_bytes = jpg_path.read_bytes() if res_i.returncode == 0 and jpg_path.is_file() else min_jpg
            return mp4_bytes, jpg_bytes, min_png
        except (OSError, subprocess.SubprocessError):
            return fallback_mp4, min_jpg, min_png


_SAMPLE_MP4, _SAMPLE_JPG, _SAMPLE_PNG = _build_media_samples()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_bytes(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def populate_isolated_env(base_dir: Path) -> dict[str, Path]:
    """在 base_dir 下构建等价完整的隔离 workspace / assets / cookies / _logs 目录树。"""
    ws = base_dir / "workspace"
    assets = base_dir / "assets"
    cookies = base_dir / "cookies"
    logs = base_dir / "_logs"
    logs.mkdir(parents=True, exist_ok=True)

    future_en = (datetime.now(timezone.utc) + timedelta(days=5)).replace(microsecond=0).isoformat()
    future_zh = (
        (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=6))
        .replace(microsecond=0)
        .isoformat()
    )

    # ------------------------------------------------------------------
    # 1. 01_inbox：candidates.json（含扩展字段与自定义未知字段）、radar 文件、veo_prompts、veo_clips
    # ------------------------------------------------------------------
    inbox_dir = ws / "01_inbox"
    candidates = [
        {
            "id": "bilibili_BV1demo01",
            "source": "bilibili",
            "url": "https://www.bilibili.com/video/BV1demo01",
            "title": "微缩雪山露营模型制作全过程",
            "author": "微缩匠人",
            "metrics": {
                "views": 880000,
                "likes": 62000,
                "followers": 15000,
                "ratio": 58.67,
                "comments": 812,
            },
            "duration_sec": 35,
            "published_at": "2026-12-10T10:00:00+00:00",
            "route": "cn_to_overseas",
            "score": 96.5,
            "selected": True,
            "thumbnail": "https://example.invalid/thumb1.jpg",
            "tags": ["微缩景观", "手工", "治愈"],
            "ratio_basis": "followers",
            "custom_preserve": {"origin_rank": 1, "note": "保留未知扩展字段"},
        },
        {
            "id": "youtube_demo02",
            "source": "youtube",
            "url": "https://www.youtube.com/shorts/demo02",
            "title": "Impossible Obsidian Fountain Optical Illusion",
            "author": "MacroLab",
            "metrics": {
                "views": 420000,
                "likes": 31000,
                "followers": 20000,
                "ratio": 21.0,
                "comments": 340,
            },
            "duration_sec": 24,
            "published_at": "2026-12-11T08:30:00+00:00",
            "route": "overseas_to_cn",
            "score": 88.2,
            "selected": False,
            "thumbnail": "https://example.invalid/thumb2.jpg",
            "tags": ["ASMR", "macro"],
            "ratio_basis": "followers",
        },
        {
            "id": "reddit_demo03",
            "source": "reddit",
            "url": "https://www.reddit.com/r/oddlysatisfying/comments/demo03",
            "title": "Glass Marble Perpetual Spiral Track",
            "author": "u/spiral_maker",
            "metrics": {
                "views": 120000,
                "likes": 9500,
                "followers": 0,
                "ratio": 12.4,
            },
            "duration_sec": 18,
            "published_at": "2026-12-11T12:00:00+00:00",
            "route": "track_a_inspiration",
            "score": 79.0,
            "selected": False,
            "tags": ["satisfying", "kinetic"],
            "ratio_basis": "baseline",
        },
    ]
    _write_json(inbox_dir / "candidates.json", candidates)
    _write_text(
        inbox_dir / "radar.html",
        "<!doctype html><html><body><h1>爆款雷达离线预览页</h1></body></html>\n",
    )
    _write_json(
        inbox_dir / "radar_last_run.json",
        {
            "time": "2026-12-12T08:00:00+00:00",
            "offline": True,
            "sources": {"youtube": {"status": "ok", "count": 1}},
            "output_count": 3,
        },
    )
    _write_json(inbox_dir / "seen.json", {"items": {"bilibili_BV1demo01": "2026-12-10"}})

    # 敏感文件诱饵（用于验证 /api/media 黑名单拦截返回 403）
    _write_text(inbox_dir / "config.yaml", "secret_key: do_not_leak\n")
    _write_text(inbox_dir / "client_secret.json", '{"installed": {"client_secret": "TOPSECRET"}}\n')
    _write_text(inbox_dir / "token.json", '{"access_token": "TOPSECRET"}\n')
    _write_text(inbox_dir / ".env", "API_KEY=TOPSECRET\n")
    _write_text(inbox_dir / "cookies" / "main.json", '{"cookie": "TOPSECRET"}\n')
    _write_bytes(inbox_dir / "zero_byte.mp4", b"")

    # veo_prompts/wl_b01.*
    prompts_dir = inbox_dir / "veo_prompts"
    _write_json(
        prompts_dir / "wl_b01.json",
        {
            "version": 1,
            "batch": "wl_b01",
            "niche": "mix",
            "seed": 1212,
            "mode": "template",
            "aspect": "9:16",
            "ideas": [
                {
                    "id": "idea_01",
                    "niche": "micro_asmr",
                    "title_en": "Dewdrop Galaxy Macro",
                    "title_zh": "露珠里的银河微距",
                    "bgm": "minimal lo-fi piano",
                    "prefix": "macro dewdrop galaxy",
                    "shots": [
                        {"n": 1, "role": "hook", "file": "idea_01_shot_1.mp4", "prompt": "Shot 1 prompt"},
                        {"n": 2, "role": "twist", "file": "idea_01_shot_2.mp4", "prompt": "Shot 2 prompt"},
                        {"n": 3, "role": "payoff", "file": "idea_01_shot_3.mp4", "prompt": "Shot 3 prompt"},
                    ],
                },
                {
                    "id": "idea_02",
                    "niche": "impossible_physics",
                    "title_en": "Floating Tea Cube",
                    "title_zh": "悬浮茶方块物理奇观",
                    "bgm": "ambient chime",
                    "prefix": "floating liquid cube",
                    "shots": [
                        {"n": 1, "role": "hook", "file": "idea_02_shot_1.mp4", "prompt": "Shot 1 prompt"},
                        {"n": 2, "role": "twist", "file": "idea_02_shot_2.mp4", "prompt": "Shot 2 prompt"},
                        {"n": 3, "role": "payoff", "file": "idea_02_shot_3.mp4", "prompt": "Shot 3 prompt"},
                    ],
                },
            ],
        },
    )
    _write_text(prompts_dir / "wl_b01.md", "# wl_b01 提示词批次\n\n- idea_01: 露珠里的银河\n")
    _write_text(prompts_dir / "wl_b01_helper.html", "<!doctype html><html><body>wl_b01 helper</body></html>\n")

    # veo_clips/wl_b01/
    clips_b01 = inbox_dir / "veo_clips" / "wl_b01"
    _write_json(
        clips_b01 / "plan.json",
        {
            "batch": "wl_b01",
            "niche": "mix",
            "track": "A",
            "route": "ai_original",
            "updated_at": "2026-12-12T01:45:13+08:00",
            "ideas": [
                {
                    "idea_id": "idea_01",
                    "job_id": "A_wl_b01_idea_01",
                    "niche": "micro_asmr",
                    "title_en": "Dewdrop Galaxy Macro",
                    "title_zh": "露珠里的银河微距",
                    "desc_en": "Macro dewdrop galaxy.",
                    "desc_zh": "露珠里的微缩银河。",
                    "tags_en": ["ASMR", "macro"],
                    "tags_zh": ["微距", "解压"],
                    "bgm": "minimal lo-fi piano",
                    "shots_expected": 3,
                    "status": "complete",
                    "clips": [
                        {"shot": 1, "role": "hook", "file": "idea_01/idea_01_shot_1.mp4"},
                        {"shot": 2, "role": "twist", "file": "idea_01/idea_01_shot_2.mp4"},
                        {"shot": 3, "role": "payoff", "file": "idea_01/idea_01_shot_3.mp4"},
                    ],
                },
                {
                    "idea_id": "idea_02",
                    "job_id": "A_wl_b01_idea_02",
                    "niche": "impossible_physics",
                    "title_en": "Floating Tea Cube",
                    "title_zh": "悬浮茶方块物理奇观",
                    "desc_en": "Floating tea cube.",
                    "desc_zh": "反重力茶方块。",
                    "tags_en": ["physics", "AI"],
                    "tags_zh": ["奇观", "AI"],
                    "bgm": "ambient chime",
                    "shots_expected": 3,
                    "status": "partial",
                    "clips": [
                        {"shot": 1, "role": "hook", "file": "idea_02/idea_02_shot_1.mp4"},
                    ],
                },
            ],
        },
    )
    _write_text(clips_b01 / "preview.html", "<!doctype html><html><body>wl_b01 preview</body></html>\n")
    _write_text(clips_b01 / "handoff_commands.ps1", "# handoff commands\npython -m render concat\n")
    _write_bytes(clips_b01 / "_thumbs" / "idea_01.jpg", _SAMPLE_JPG)
    _write_bytes(clips_b01 / "_thumbs" / "idea_02.jpg", _SAMPLE_JPG)
    for shot_idx in (1, 2, 3):
        _write_bytes(clips_b01 / "idea_01" / f"idea_01_shot_{shot_idx}.mp4", _SAMPLE_MP4)
    _write_json(
        clips_b01 / "idea_01" / "meta_hint.json",
        {
            "job_id": "A_wl_b01_idea_01",
            "track": "A",
            "route": "ai_original",
            "title_en": "Dewdrop Galaxy Macro",
            "title_zh": "露珠里的银河微距",
            "ai_generated": True,
        },
    )
    _write_bytes(clips_b01 / "idea_02" / "idea_02_shot_1.mp4", _SAMPLE_MP4)
    _write_json(
        clips_b01 / "idea_02" / "meta_hint.json",
        {
            "job_id": "A_wl_b01_idea_02",
            "track": "A",
            "route": "ai_original",
            "title_en": "Floating Tea Cube",
            "title_zh": "悬浮茶方块物理奇观",
            "ai_generated": True,
        },
    )

    # ------------------------------------------------------------------
    # 2. novels/midnight_mart/（包含 ep01 与 ep02，验证动态集数而非硬编码）
    # ------------------------------------------------------------------
    novel_dir = ws / "novels" / "midnight_mart"
    _write_json(
        novel_dir / "bible.json",
        {
            "series_id": "midnight_mart",
            "title_zh": "凌晨三点的24小时便利店守则",
            "title_en": "Midnight Mart Rules",
            "premise": "夜班店员林默在便利店执行五条互相冲突的守则。",
            "surface_rules": [
                "1.凌晨3:00自动门开启无人进来请说欢迎光临",
                "2.冷柜第三排只放蓝盖矿泉水",
            ],
            "hidden_truth": "便利店是一个规则状态机。",
            "visual_anchor": "35mm dark atmospheric horror film, 9:16 vertical",
            "planned_episodes": 10,
        },
    )
    _write_json(
        novel_dir / "outline.json",
        [
            {
                "ep": 1,
                "title_zh": "夜班入职，收银台下的血字",
                "title_en": "The Bloody Midnight Shift",
                "focus_rule": "rule_1",
                "plot_summary": "林默遭遇凌晨三点的自动门异常。",
                "cliffhanger": "黄雨衣身影出现在监控盲区。",
            },
            {
                "ep": 2,
                "title_zh": "冷柜里的违规红盖矿泉水",
                "title_en": "The Forbidden Red Cap",
                "focus_rule": "rule_2",
                "plot_summary": "冷柜第三排突然出现红盖水瓶。",
                "cliffhanger": "铁盒底部传来指甲刮擦声。",
            },
        ],
    )
    _write_text(
        novel_dir / "chapters" / "ep01.md",
        "# 第1集：夜班入职\n\n凌晨两点五十九分，收银台上的电子钟卡死了。<script>alert('xss')</script>\n",
    )
    _write_text(
        novel_dir / "chapters" / "ep02.md",
        "# 第2集：红盖矿泉水\n\n冷柜的荧光灯闪烁了两下，第三排多出一瓶红盖水。\n",
    )
    for ep_no in (1, 2):
        _write_json(
            novel_dir / "storyboards" / f"ep{ep_no:02d}_storyboard.json",
            {
                "ep": ep_no,
                "series_id": "midnight_mart",
                "title_zh": f"第{ep_no}集分镜",
                "title_en": f"Episode {ep_no} Storyboard",
                "desc_zh": f"第{ep_no}集规则怪谈分镜说明",
                "desc_en": f"Episode {ep_no} rules horror storyboard",
                "tags_zh": ["规则怪谈", "悬疑"],
                "tags_en": ["RulesHorror"],
                "shots": [
                    {
                        "shot_index": 1,
                        "beat": f"第{ep_no}集开场异象",
                        "scene_zh": "第一人称视角扫过便利店冷柜",
                        "veo_prompt": f"POV convenience store shot ep{ep_no}",
                        "narration_zh": f"第{ep_no}集旁白内容。",
                        "narration_en": f"Episode {ep_no} narration.",
                        "filename": f"ep{ep_no:02d}_shot_1.mp4",
                    }
                ],
            },
        )
        _write_text(
            novel_dir / "storyboards" / f"ep{ep_no:02d}_helper.html",
            f"<!doctype html><html><body>ep{ep_no:02d} helper</body></html>\n",
        )
        _write_bytes(novel_dir / "clips" / f"ep{ep_no:02d}" / f"ep{ep_no:02d}_shot_1.mp4", _SAMPLE_MP4)

    # ------------------------------------------------------------------
    # 3. 02_processing/
    # ------------------------------------------------------------------
    proc_dir = ws / "02_processing" / "A_wl_b01_idea_01"
    _write_json(proc_dir / "copy.json", {"title_zh": "露珠里的银河", "title_en": "Dewdrop Galaxy"})
    _write_json(proc_dir / "render_info.json", {"duration_sec": 24.0, "resolution": "1080x1920"})
    _write_text(proc_dir / "subs.ass", "[Script Info]\nTitle: Demo Subs\n")
    _write_bytes(proc_dir / "source.mp4", _SAMPLE_MP4)

    # ------------------------------------------------------------------
    # 4. 03_ready/（标准 meta.json + 双语视频 + 未知扩展字段）
    # ------------------------------------------------------------------
    ready_job = ws / "03_ready" / "A_wl_b01_idea_02"
    _write_bytes(ready_job / "video.mp4", _SAMPLE_MP4)
    _write_bytes(ready_job / "cover.jpg", _SAMPLE_JPG)
    _write_bytes(ready_job / "video_zh.mp4", _SAMPLE_MP4)
    _write_bytes(ready_job / "cover_zh.jpg", _SAMPLE_JPG)
    _write_json(
        ready_job / "meta.json",
        {
            "job_id": "A_wl_b01_idea_02",
            "track": "A",
            "route": "ai_original",
            "video_path": "video.mp4",
            "cover_path": "cover.jpg",
            "video_path_en": "video.mp4",
            "cover_path_en": "cover.jpg",
            "video_path_zh": "video_zh.mp4",
            "cover_path_zh": "cover_zh.jpg",
            "title_en": "Compact Mountain Camp Setup in a Box!",
            "title_zh": "桌面上的微缩雪山露营景观",
            "desc_en": "Tiny mountain diorama made with AI.",
            "desc_zh": "把雪山露营地搬上桌面的微缩奇观。",
            "tags_en": ["miniature", "AI"],
            "tags_zh": ["微缩景观", "治愈"],
            "ai_generated": True,
            "source_url": "",
            "extra_top_field": "preserve_me_top",
            "targets": [
                {
                    "platform": "youtube",
                    "account": "main",
                    "lang": "en",
                    "publish_at": future_en,
                    "custom_target_ext": {"priority": 10},
                },
                {
                    "platform": "douyin",
                    "account": "main",
                    "lang": "zh",
                    "publish_at": future_zh,
                    "custom_target_ext": {"cover_crop": "vertical"},
                },
            ],
        },
    )
    _write_text(ws / "03_ready" / "review_wl_b01.html", "<!doctype html><html><body>review</body></html>\n")

    # ------------------------------------------------------------------
    # 5. 04_published/（含归档时间戳后缀目录 + 含 ANSI 转义序列的 publish_log.jsonl）
    # ------------------------------------------------------------------
    pub_job = ws / "04_published" / "A_wl_b01_idea_01__20261212T100000"
    _write_bytes(pub_job / "video.mp4", _SAMPLE_MP4)
    _write_bytes(pub_job / "cover.jpg", _SAMPLE_JPG)
    _write_bytes(pub_job / "video_zh.mp4", _SAMPLE_MP4)
    _write_bytes(pub_job / "cover_zh.jpg", _SAMPLE_JPG)
    _write_json(
        pub_job / "meta.json",
        {
            "job_id": "A_wl_b01_idea_01",
            "track": "A",
            "route": "ai_original",
            "video_path": "video.mp4",
            "cover_path": "cover.jpg",
            "title_en": "Dewdrop Galaxy",
            "title_zh": "露珠里的银河",
            "desc_en": "Macro dewdrop.",
            "desc_zh": "露珠里的银河。",
            "tags_en": ["ASMR"],
            "tags_zh": ["微距"],
            "ai_generated": True,
            "source_url": "",
            "targets": [
                {"platform": "youtube", "account": "main", "lang": "en", "publish_at": None},
                {"platform": "douyin", "account": "main", "lang": "zh", "publish_at": None},
            ],
        },
    )

    log_lines = [
        {
            "ts": "2026-12-12T01:51:25+00:00",
            "job_id": "A_wl_b01_idea_01",
            "platform": "youtube",
            "account": "main",
            "lang": "en",
            "status": "success",
            "success": True,
            "publish_at": None,
            "video_id": "demoVid001",
            "url": "https://www.youtube.com/shorts/demoVid001",
            "error": None,
            "error_type": None,
            "ai_generated": True,
            "ai_declaration": "confirmed",
            "extra": {"privacyStatus": "private"},
        },
        {
            "ts": "2026-12-12T02:10:00+00:00",
            "job_id": "A_wl_b01_idea_02",
            "platform": "douyin",
            "account": "main",
            "lang": "zh",
            "status": "failed",
            "success": False,
            "publish_at": future_zh,
            "video_id": None,
            "url": None,
            "error": "\u001b[38;2;220;173;90mWARNING\u001b[0m: 检测到验证码弹窗",
            "error_type": "auth",
            "ai_generated": True,
            "ai_declaration": None,
            "extra": {
                "output_tail": "\u001b[38;2;61;208;141mINFO\u001b[0m: 上传超时",
            },
        },
    ]
    _write_text(
        ws / "04_published" / "publish_log.jsonl",
        "\n".join(json.dumps(r, ensure_ascii=False) for r in log_lines) + "\n",
    )

    # ------------------------------------------------------------------
    # 6. assets/brand/dreamlet_verse/ & archive_wonderloop/
    # ------------------------------------------------------------------
    brand_dir = assets / "brand"
    _write_text(brand_dir / "README.md", "# Dreamlet Verse\n\n官方频道：@dreamletverse\n")
    _write_bytes(brand_dir / "dreamlet_verse" / "avatar_dreamlet_1.png", _SAMPLE_PNG)
    _write_bytes(brand_dir / "dreamlet_verse" / "avatar_dreamlet_2.png", _SAMPLE_PNG)
    _write_bytes(brand_dir / "dreamlet_verse" / "banner.png", _SAMPLE_PNG)
    _write_bytes(brand_dir / "dreamlet_verse" / "banner_bg.jpg", _SAMPLE_JPG)
    _write_bytes(brand_dir / "archive_wonderloop" / "avatar_wonderloop_1.png", _SAMPLE_PNG)

    # ------------------------------------------------------------------
    # 7. cookies/（脱敏测试用假凭据，严禁内容泄露）
    # ------------------------------------------------------------------
    _write_text(cookies / "youtube" / "token_main.json", '{"refresh_token": "DO_NOT_EXPOSE_YT"}\n')
    _write_text(cookies / "douyin" / "main.json", '{"cookie": "DO_NOT_EXPOSE_DY"}\n')

    return {
        "workspace": ws,
        "assets": assets,
        "cookies": cookies,
        "logs": logs,
    }


def make_isolated_config(tmp_path: Path) -> ConsoleConfig:
    """构造完全绑定在 tmp_path 下的 ConsoleConfig。"""
    env_paths = populate_isolated_env(tmp_path)
    base_cfg = load_console_config(
        repo_root=REPO_ROOT,
        workspace=env_paths["workspace"],
        assets=env_paths["assets"],
        host="127.0.0.1",
        port=0,
    )
    return replace(
        base_cfg,
        cookies_dir=env_paths["cookies"],
        logs_dir=env_paths["logs"],
    )


@pytest.fixture()
def isolated_cfg(tmp_path: Path) -> ConsoleConfig:
    """为每个测试提供独立的隔离 ConsoleConfig，绝不污染真实 workspace/ 与 console/_logs/。"""
    return make_isolated_config(tmp_path)


@pytest.fixture()
def sample_mp4_bytes() -> bytes:
    """返回测试夹具中使用的 MP4 样本字节。"""
    return _SAMPLE_MP4
