"""独立离线自动化验收入口：python -m console.selftest。

特点：
1. 完全使用 tempfile.TemporaryDirectory() 隔离临时目录，绝不读写或污染真实 workspace/。
2. 零外网依赖、零真实平台登录态依赖、零 pytest 依赖，单命令即可完成端到端冒烟验真。
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from console.config import ConsoleConfig, load_console_config
from console.server import create_app
from console.validators import validate_candidates
from publish.config import load_config as load_publish_config
from publish.models import load_job as load_publish_job
from publish.models import validate_job as publish_validate_job

REPO_ROOT = Path(__file__).resolve().parent.parent


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def _find_ffmpeg_exe() -> Path | None:
    for rel in ("vendor/ffmpeg/bin/ffmpeg.EXE", "vendor/ffmpeg/bin/ffmpeg.exe"):
        cand = REPO_ROOT / rel
        if cand.is_file():
            return cand
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _generate_dummy_media(tmp_dir: Path) -> tuple[bytes, bytes, bytes]:
    min_png = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    min_jpg = (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
        b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
        b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00"
        b"\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01"
        b"\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05"
        b"\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xfb\xd3\xff\xd9"
    )
    fallback_mp4 = (
        b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        b"\x00\x00\x00\x20mdat" + (b"\x00" * 24)
    )

    ffmpeg = _find_ffmpeg_exe()
    if ffmpeg is None:
        return fallback_mp4, min_jpg, min_png

    mp4_file = tmp_dir / "_gen_sample.mp4"
    jpg_file = tmp_dir / "_gen_sample.jpg"
    try:
        r1 = subprocess.run(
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
                str(mp4_file),
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )
        r2 = subprocess.run(
            [
                str(ffmpeg),
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=0x3b82f6:s=64x64:d=0.1",
                "-frames:v",
                "1",
                str(jpg_file),
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )
        mp4_b = mp4_file.read_bytes() if r1.returncode == 0 and mp4_file.is_file() else fallback_mp4
        jpg_b = jpg_file.read_bytes() if r2.returncode == 0 and jpg_file.is_file() else min_jpg
        return mp4_b, jpg_b, min_png
    except (OSError, subprocess.SubprocessError):
        return fallback_mp4, min_jpg, min_png


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_bytes(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def _build_selftest_config(base_dir: Path) -> tuple[ConsoleConfig, bytes]:
    ws = base_dir / "workspace"
    assets = base_dir / "assets"
    cookies = base_dir / "cookies"
    logs = base_dir / "_logs"
    logs.mkdir(parents=True, exist_ok=True)

    mp4_bytes, jpg_bytes, png_bytes = _generate_dummy_media(base_dir)
    future_en = (datetime.now(timezone.utc) + timedelta(days=5)).replace(microsecond=0).isoformat()
    future_zh = (
        (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=6))
        .replace(microsecond=0)
        .isoformat()
    )

    inbox = ws / "01_inbox"
    _write_json(
        inbox / "candidates.json",
        [
            {
                "id": "bilibili_BV1selftest",
                "source": "bilibili",
                "url": "https://www.bilibili.com/video/BV1selftest",
                "title": "微缩景观自测候选",
                "author": "测试作者",
                "metrics": {"views": 100000, "likes": 8000, "followers": 2000, "ratio": 50.0, "comments": 120},
                "duration_sec": 30,
                "published_at": "2026-12-10T10:00:00+00:00",
                "route": "cn_to_overseas",
                "score": 95.0,
                "selected": False,
                "thumbnail": "https://example.invalid/t1.jpg",
                "tags": ["微缩", "手工"],
                "ratio_basis": "followers",
                "selftest_ext": "keep_me",
            }
        ],
    )
    _write_text(inbox / "radar.html", "<!doctype html><html><body>radar</body></html>\n")
    _write_json(inbox / "radar_last_run.json", {"time": "2026-12-12T08:00:00+00:00", "offline": True, "sources": {}, "output_count": 1})
    _write_json(inbox / "seen.json", {"items": {}})
    _write_text(inbox / "config.yaml", "secret: nope\n")

    # trackA
    _write_json(
        inbox / "veo_prompts" / "wl_b01.json",
        {
            "version": 1,
            "batch": "wl_b01",
            "niche": "mix",
            "ideas": [
                {
                    "id": "idea_01",
                    "niche": "micro_asmr",
                    "title_zh": "露珠银河",
                    "title_en": "Dewdrop Galaxy",
                    "shots": [{"n": 1, "role": "hook", "file": "idea_01_shot_1.mp4", "prompt": "p1"}],
                }
            ],
        },
    )
    clips_b01 = inbox / "veo_clips" / "wl_b01"
    _write_json(
        clips_b01 / "plan.json",
        {
            "batch": "wl_b01",
            "niche": "mix",
            "ideas": [
                {
                    "idea_id": "idea_01",
                    "job_id": "A_wl_b01_idea_01",
                    "niche": "micro_asmr",
                    "title_zh": "露珠银河",
                    "title_en": "Dewdrop Galaxy",
                    "shots_expected": 1,
                    "status": "complete",
                    "clips": [{"shot": 1, "role": "hook", "file": "idea_01/idea_01_shot_1.mp4"}],
                }
            ],
        },
    )
    _write_bytes(clips_b01 / "_thumbs" / "idea_01.jpg", jpg_bytes)
    _write_bytes(clips_b01 / "idea_01" / "idea_01_shot_1.mp4", mp4_bytes)
    _write_json(clips_b01 / "idea_01" / "meta_hint.json", {"job_id": "A_wl_b01_idea_01"})

    # novel (ep01 + ep02)
    novel_dir = ws / "novels" / "midnight_mart"
    _write_json(
        novel_dir / "bible.json",
        {
            "series_id": "midnight_mart",
            "title_zh": "凌晨三点的便利店守则",
            "title_en": "Midnight Mart Rules",
            "planned_episodes": 10,
        },
    )
    _write_json(
        novel_dir / "outline.json",
        [
            {"ep": 1, "title_zh": "第1集", "title_en": "Ep 1"},
            {"ep": 2, "title_zh": "第2集", "title_en": "Ep 2"},
        ],
    )
    for ep in (1, 2):
        _write_text(novel_dir / "chapters" / f"ep{ep:02d}.md", f"# 第{ep}集\n\n测试正文\n")
        _write_json(
            novel_dir / "storyboards" / f"ep{ep:02d}_storyboard.json",
            {"ep": ep, "shots": [{"shot_index": 1, "filename": f"ep{ep:02d}_shot_1.mp4"}]},
        )
        _write_bytes(novel_dir / "clips" / f"ep{ep:02d}" / f"ep{ep:02d}_shot_1.mp4", mp4_bytes)

    # processing & ready
    _write_json(ws / "02_processing" / "A_wl_b01_idea_01" / "render_info.json", {"duration_sec": 12.0})
    ready_job = ws / "03_ready" / "A_wl_b01_idea_02"
    _write_bytes(ready_job / "video.mp4", mp4_bytes)
    _write_bytes(ready_job / "cover.jpg", jpg_bytes)
    _write_bytes(ready_job / "video_zh.mp4", mp4_bytes)
    _write_bytes(ready_job / "cover_zh.jpg", jpg_bytes)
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
            "title_en": "Self-Test Miniature Camp",
            "title_zh": "自测微缩露营景观",
            "desc_en": "Self-test desc en.",
            "desc_zh": "自测中文简介。",
            "tags_en": ["miniature"],
            "tags_zh": ["微缩"],
            "ai_generated": True,
            "source_url": "",
            "targets": [
                {"platform": "youtube", "account": "main", "lang": "en", "publish_at": future_en, "ext_keep": 1},
                {"platform": "douyin", "account": "main", "lang": "zh", "publish_at": future_zh},
            ],
        },
    )

    # published
    pub_job = ws / "04_published" / "A_wl_b01_idea_01__20261212T100000"
    _write_bytes(pub_job / "video.mp4", mp4_bytes)
    _write_bytes(pub_job / "cover.jpg", jpg_bytes)
    _write_json(pub_job / "meta.json", {"job_id": "A_wl_b01_idea_01", "targets": []})
    _write_text(
        ws / "04_published" / "publish_log.jsonl",
        json.dumps(
            {
                "ts": "2026-12-12T02:00:00+00:00",
                "job_id": "A_wl_b01_idea_02",
                "platform": "douyin",
                "account": "main",
                "lang": "zh",
                "status": "failed",
                "success": False,
                "error": "\u001b[31mERROR\u001b[0m: 模拟报错",
                "extra": {"output_tail": "\u001b[32mOK\u001b[0m"},
            },
            ensure_ascii=False,
        )
        + "\n",
    )

    # assets & cookies
    _write_text(assets / "brand" / "README.md", "# Dreamlet Verse\n")
    _write_bytes(assets / "brand" / "dreamlet_verse" / "avatar_dreamlet_2.png", png_bytes)
    _write_bytes(assets / "brand" / "dreamlet_verse" / "banner.png", png_bytes)
    _write_text(cookies / "youtube" / "token_main.json", '{"refresh_token": "SECRET"}\n')

    base_cfg = load_console_config(
        repo_root=REPO_ROOT,
        workspace=ws,
        assets=assets,
        host="127.0.0.1",
        port=0,
    )
    cfg = replace(base_cfg, cookies_dir=cookies, logs_dir=logs)
    return cfg, mp4_bytes


async def _poll_task(session: aiohttp.ClientSession, base_url: str, task_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 45.0
    after_line = 0
    while time.monotonic() < deadline:
        async with session.get(f"{base_url}/api/tasks/{task_id}?after_line={after_line}") as r:
            assert r.status == 200
            data = await r.json()
            after_line = int(data["next_line"])
            task = data["task"]
            if task["status"] in ("succeeded", "failed", "cancelled"):
                return task
        await asyncio.sleep(0.15)
    raise RuntimeError(f"任务 {task_id} 超时未完成")


async def _run_selftest_async() -> list[tuple[str, float]]:
    results: list[tuple[str, float]] = []

    with tempfile.TemporaryDirectory(prefix="mf_console_selftest_") as tmpd:
        cfg, mp4_bytes = _build_selftest_config(Path(tmpd))
        app = create_app(cfg)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, host="127.0.0.1", port=0)
            await site.start()
            assert site._server and site._server.sockets
            port = int(site._server.sockets[0].getsockname()[1])
            base_url = f"http://127.0.0.1:{port}"

            async with aiohttp.ClientSession() as session:
                # 阶段 1：静态首页与 6 个视图模块 + 零外部 CDN 检查
                t0 = time.monotonic()
                cdn_re = re.compile(r"""(?:src|href)\s*=\s*["']https?://""", re.IGNORECASE)
                for p in (
                    "/",
                    "/static/styles.css",
                    "/static/app.js",
                    "/static/views/overview.js",
                    "/static/views/radar.js",
                    "/static/views/trackA.js",
                    "/static/views/novel.js",
                    "/static/views/render.js",
                    "/static/views/publish.js",
                ):
                    async with session.get(f"{base_url}{p}") as r:
                        assert r.status == 200, f"GET {p} 返回 {r.status}"
                        txt = await r.text()
                        assert not cdn_re.search(txt), f"{p} 存在外网 CDN 引用"
                results.append(("静态页与 6 个视图可访问性（零外网 CDN）", time.monotonic() - t0))

                # 阶段 2：全量只读接口、动态小说多集数与 ANSI 清洗
                t0 = time.monotonic()
                for ep in (
                    "/api/health",
                    "/api/overview",
                    "/api/brand",
                    "/api/radar",
                    "/api/trackA",
                    "/api/trackA/batches/wl_b01",
                    "/api/novel/series",
                    "/api/novel/series/midnight_mart",
                    "/api/render/jobs",
                    "/api/publish/state",
                ):
                    async with session.get(f"{base_url}{ep}") as r:
                        assert r.status == 200, f"GET {ep} 返回 {r.status}"
                        payload = await r.json()
                        if ep == "/api/novel/series/midnight_mart":
                            assert [c["ep"] for c in payload["chapters"]] == [1, 2]
                        if ep == "/api/publish/state":
                            assert payload["published_jobs"][0]["job_id"] == "A_wl_b01_idea_01"
                            assert "\x1b[" not in payload["logs"][0]["error"]
                results.append(("全模块只读接口（含动态集数与日志 ANSI 清洗）", time.monotonic() - t0))

                # 阶段 3：HTTP Range 206/416 与本地 CSRF / 敏感文件 403 / 415 拦截
                t0 = time.monotonic()
                v_url = f"{base_url}/api/media/workspace/03_ready/A_wl_b01_idea_02/video.mp4"
                async with session.get(v_url, headers={"Range": "bytes=0-15"}) as r:
                    assert r.status == 206
                    assert await r.read() == mp4_bytes[:16]
                async with session.get(v_url, headers={"Range": "bytes=9999999-"}) as r:
                    assert r.status == 416
                async with session.get(f"{base_url}/api/media/workspace/01_inbox/config.yaml") as r:
                    assert r.status == 403
                async with session.get(f"{base_url}/api/health", headers={"Host": "evil.example.com"}) as r:
                    assert r.status == 403
                async with session.patch(
                    f"{base_url}/api/radar/candidates",
                    data="{}",
                    headers={"Content-Type": "text/plain"},
                ) as r:
                    assert r.status == 415
                results.append(("HTTP Range 206/416 流媒体与安全沙箱/CSRF 防护", time.monotonic() - t0))

                # 阶段 4：数据写回、round-trip 保真与 publish.models.validate_job 交叉校验
                t0 = time.monotonic()
                async with session.patch(
                    f"{base_url}/api/radar/candidates",
                    json={"updates": [{"id": "bilibili_BV1selftest", "selected": True}]},
                ) as r:
                    assert r.status == 200
                    assert (await r.json())["selected_count"] == 1
                saved_cands = json.loads((cfg.inbox_dir / "candidates.json").read_text(encoding="utf-8"))
                assert validate_candidates(saved_cands) == []
                assert saved_cands[0]["selftest_ext"] == "keep_me"

                async with session.put(
                    f"{base_url}/api/radar/inbox",
                    json={"content": "# 注释保留\nhttps://www.youtube.com/shorts/selftest1\n"},
                ) as r:
                    assert r.status == 200
                    assert (await r.json())["url_count"] == 1
                async with session.put(
                    f"{base_url}/api/radar/inbox",
                    json={"content": "# ok\nbad_url_line2\n"},
                ) as r:
                    assert r.status == 422
                    assert any("第 2 行" in d for d in (await r.json())["details"])

                job_dir = cfg.ready_dir / "A_wl_b01_idea_02"
                orig_meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
                edited_meta = copy.deepcopy(orig_meta)
                edited_meta["title_zh"] = "自测更新后的中文标题"
                edited_meta["targets"][0].pop("ext_keep", None)
                async with session.put(
                    f"{base_url}/api/render/ready/A_wl_b01_idea_02/meta",
                    json={"meta": edited_meta},
                ) as r:
                    assert r.status == 200
                saved_meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
                assert saved_meta["targets"][0]["ext_keep"] == 1
                pub_rep = publish_validate_job(load_publish_job(job_dir), load_publish_config())
                assert pub_rep.ok is True, f"publish.models 校验失败: {pub_rep.all_errors()}"

                bad_meta = copy.deepcopy(orig_meta)
                bad_meta["title_zh"] = ""
                async with session.put(
                    f"{base_url}/api/render/ready/A_wl_b01_idea_02/meta",
                    json={"meta": bad_meta},
                ) as r:
                    assert r.status == 422
                results.append(("数据编辑写回、round-trip 保真与双模块契约校验", time.monotonic() - t0))

                # 阶段 5：异步 CLI 任务调度（radar.run --offline-sample 与 publish.run --dry-run）
                t0 = time.monotonic()
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={"action": "radar.run", "params": {"dry_run": True, "limit": 3}},
                ) as r:
                    assert r.status == 202
                    r_tid = (await r.json())["task"]["task_id"]
                assert (await _poll_task(session, base_url, r_tid))["status"] == "succeeded"

                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={"action": "publish.run", "params": {"dry_run": True}},
                ) as r:
                    assert r.status == 202
                    p_tid = (await r.json())["task"]["task_id"]
                assert (await _poll_task(session, base_url, p_tid))["status"] == "succeeded"
                results.append(("异步 CLI 任务调度（radar / publish 干跑）", time.monotonic() - t0))

                # 阶段 6：Publish 真实发布二次确认与一次性令牌防重放
                t0 = time.monotonic()
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={"action": "publish.run", "params": {"dry_run": "false"}},
                ) as r:
                    assert r.status == 422
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={"action": "publish.run", "params": {"dry_run": False}},
                ) as r:
                    assert r.status == 403

                noop_flt = {"job": ["selftest_noop"], "limit": 1, "no_move": False, "force": False}
                async with session.post(f"{base_url}/api/publish/confirm-token", json=noop_flt) as r:
                    assert r.status == 200
                    tok = (await r.json())["confirm_token"]

                # 参数篡改 -> 403
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={
                        "action": "publish.run",
                        "params": {
                            **noop_flt,
                            "limit": 9,
                            "dry_run": False,
                            "confirm_token": tok,
                            "confirm_phrase": "确认真实发布",
                        },
                    },
                ) as r:
                    assert r.status == 403

                # 正确令牌消费 -> 202 并完成，第二次重放 -> 403
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={
                        "action": "publish.run",
                        "params": {
                            **noop_flt,
                            "dry_run": False,
                            "confirm_token": tok,
                            "confirm_phrase": "确认真实发布",
                        },
                    },
                ) as r:
                    assert r.status == 202
                    real_tid = (await r.json())["task"]["task_id"]
                assert (await _poll_task(session, base_url, real_tid))["status"] == "succeeded"

                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={
                        "action": "publish.run",
                        "params": {
                            **noop_flt,
                            "dry_run": False,
                            "confirm_token": tok,
                            "confirm_phrase": "确认真实发布",
                        },
                    },
                ) as r:
                    assert r.status == 403
                results.append(("Publish 二次确认与一次性令牌防重放拦截", time.monotonic() - t0))

        finally:
            await runner.cleanup()

    return results


def main() -> int:
    _configure_stdio_utf8()
    total_start = time.monotonic()
    print("=" * 64)
    print("Media Factory 本地 Web 控制台离线自动化验收 (console.selftest)")
    print("隔离模式: tempfile.TemporaryDirectory（零外网 / 零真实登录态 / 零真实工作区写入）")
    print("=" * 64, flush=True)

    try:
        stages = asyncio.run(_run_selftest_async())
    except Exception as exc:  # noqa: BLE001
        print(f"\n[FAIL] 验收未通过: {exc}", file=sys.stderr, flush=True)
        return 1

    for idx, (label, elapsed) in enumerate(stages, start=1):
        print(f"  [{idx}/{len(stages)}] PASS  {label} ({elapsed:.2f}s)")

    total_elapsed = time.monotonic() - total_start
    print("-" * 64)
    print(f"CONSOLE SELFTEST PASSED: {len(stages)}/{len(stages)} 项全部通过 ({total_elapsed:.2f}s)")
    print("=" * 64, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
