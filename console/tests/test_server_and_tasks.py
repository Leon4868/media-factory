"""aiohttp 服务端接口、HTTP 206 Range 流媒体、CSRF 防护、异步 CLI 调度与 Publish 二次确认测试。"""
from __future__ import annotations

import ast
import asyncio
import json
import re
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp.test_utils import TestServer
from yarl import URL

from console.config import ConsoleConfig
from console.server import create_app


async def _poll_task_until_done(
    session: aiohttp.ClientSession,
    server: TestServer,
    task_id: str,
    *,
    timeout_sec: float = 45.0,
) -> tuple[dict[str, Any], list[str]]:
    """以增量游标 ?after_line= 轮询异步任务直到终态，返回 (task, all_lines)。"""
    deadline = asyncio.get_running_loop().time() + timeout_sec
    after_line = 0
    collected_lines: list[str] = []
    last_task: dict[str, Any] = {}

    while asyncio.get_running_loop().time() < deadline:
        async with session.get(
            server.make_url(f"/api/tasks/{task_id}?after_line={after_line}")
        ) as resp:
            assert resp.status == 200
            data = await resp.json()
            last_task = data["task"]
            new_lines = data.get("lines") or []
            if new_lines:
                collected_lines.extend(new_lines)
                after_line = int(data["next_line"])
            assert data["after_line"] <= after_line

            if last_task["status"] in ("succeeded", "failed", "cancelled"):
                # 再拉取一次确保末尾日志完整落袋
                async with session.get(
                    server.make_url(f"/api/tasks/{task_id}?after_line={after_line}")
                ) as tail_resp:
                    assert tail_resp.status == 200
                    tail_data = await tail_resp.json()
                    collected_lines.extend(tail_data.get("lines") or [])
                    last_task = tail_data["task"]
                return last_task, collected_lines

        await asyncio.sleep(0.15)

    raise AssertionError(f"任务 {task_id} 超时未完成，最后状态: {last_task}")


# ----------------------------------------------------------------------
# 1. 静态页面、6 个前端视图 JS、中文界面与零外部 CDN 检查
# ----------------------------------------------------------------------
def test_static_pages_and_views_zero_cdn_and_chinese_ui(isolated_cfg: ConsoleConfig) -> None:
    """验证首页、styles.css、app.js 与 6 个视图 JS 均 HTTP 200，含预期中文文案且零外部 CDN。"""

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            static_paths = [
                "/",
                "/static/styles.css",
                "/static/app.js",
                "/static/views/overview.js",
                "/static/views/radar.js",
                "/static/views/trackA.js",
                "/static/views/novel.js",
                "/static/views/render.js",
                "/static/views/publish.js",
            ]
            cdn_pattern = re.compile(
                r"""(?:src|href)\s*=\s*["']https?://|import\s+[^;]*["']https?://""",
                re.IGNORECASE,
            )

            texts: dict[str, str] = {}
            for path in static_paths:
                async with session.get(server.make_url(path)) as resp:
                    assert resp.status == 200, f"GET {path} 应返回 200，实际 {resp.status}"
                    assert resp.headers.get("Access-Control-Allow-Origin") != "*"
                    body = await resp.text()
                    assert body.strip(), f"GET {path} 响应体不应为空"
                    assert not cdn_pattern.search(body), f"{path} 检测到外部 CDN 引用"
                    texts[path] = body

            # 首页包含 6 个核心中文导航入口
            index_html = texts["/"]
            for marker in (
                "Media Factory 工作室控制台",
                "全局总览",
                "爆款雷达",
                "轨道 A 视觉奇观",
                "怪谈小说与漫剧",
                "成片渲染与品牌",
                "多平台发布",
                "任务终端",
            ):
                assert marker in index_html, f"index.html 缺少中文界面元素: {marker}"

            # 校验视图模块中的关键中文功能文案
            assert "全局总览" in texts["/static/views/overview.js"]
            assert "爆款雷达" in texts["/static/views/radar.js"]
            assert "轨道 A" in texts["/static/views/trackA.js"]
            assert "世界观" in texts["/static/views/novel.js"]
            assert "待发成片" in texts["/static/views/render.js"]
            assert "确认真实发布" in texts["/static/views/publish.js"]

    asyncio.run(_run())


# ----------------------------------------------------------------------
# 2. 全部核心只读 API 契约与字段精确校验
# ----------------------------------------------------------------------
def test_all_read_apis_return_200_and_exact_fields(isolated_cfg: ConsoleConfig) -> None:
    """验证 /api/health, overview, brand, radar, trackA, novel, render, publish 接口结构准确。"""

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            # 1) /api/health
            async with session.get(server.make_url("/api/health")) as r:
                assert r.status == 200
                health = await r.json()
                assert health["status"] == "ok"
                assert health["workspace_dir"] == str(isolated_cfg.workspace_dir)
                assert isinstance(health["ffmpeg_ready"], bool)

            # 2) /api/overview
            async with session.get(server.make_url("/api/overview")) as r:
                assert r.status == 200
                ov = await r.json()
                counts = ov["counts"]
                assert counts["candidates_total"] == 3
                assert counts["candidates_selected"] == 1
                assert counts["inbox_urls"] == 0
                assert counts["tracka_batches"] == 1
                assert counts["novel_series"] == 1
                assert counts["novel_episodes"] == 2
                assert counts["processing_jobs"] == 1
                assert counts["ready_jobs"] == 1
                assert counts["published_jobs"] == 1
                assert counts["publish_log_total"] == 2
                assert counts["publish_log_success"] == 1
                assert counts["publish_log_failed"] == 1
                # 账号列表仅含脱敏别名，不含凭据内容
                assert ov["accounts"]["youtube"] == ["main"]
                assert ov["accounts"]["douyin"] == ["main"]
                assert "DO_NOT_EXPOSE" not in json.dumps(ov, ensure_ascii=False)
                assert ov["brand"]["active_channel"] == "dreamlet_verse"
                assert ov["brand"]["recommended_avatar_url"].endswith("avatar_dreamlet_2.png")

            # 3) /api/brand
            async with session.get(server.make_url("/api/brand")) as r:
                assert r.status == 200
                brand = await r.json()
                assert "Dreamlet Verse" in brand["readme"]
                gids = [g["id"] for g in brand["groups"]]
                assert gids == ["dreamlet_verse", "archive_wonderloop"]
                rec_assets = [a for a in brand["groups"][0]["assets"] if a["recommended"]]
                assert len(rec_assets) == 1 and rec_assets[0]["name"] == "avatar_dreamlet_2.png"

            # 4) /api/radar 及查询过滤
            async with session.get(server.make_url("/api/radar")) as r:
                assert r.status == 200
                rad = await r.json()
                assert rad["total"] == 3
                assert rad["selected_count"] == 1
                assert rad["seen_count"] == 1
                assert rad["radar_html_url"] == "/api/media/workspace/01_inbox/radar.html"
                assert rad["inbox"]["exists"] is False

            async with session.get(server.make_url("/api/radar?source=youtube&selected=false")) as r:
                assert r.status == 200
                rad_f = await r.json()
                assert len(rad_f["candidates"]) == 1
                assert rad_f["candidates"][0]["id"] == "youtube_demo02"

            # 5) /api/trackA & /api/trackA/batches/wl_b01
            async with session.get(server.make_url("/api/trackA")) as r:
                assert r.status == 200
                ta = await r.json()
                assert len(ta["batches"]) == 1
                b0 = ta["batches"][0]
                assert b0["batch"] == "wl_b01"
                assert b0["idea_count"] == 2
                assert b0["complete_count"] == 1
                assert b0["partial_count"] == 1

            async with session.get(server.make_url("/api/trackA/batches/wl_b01")) as r:
                assert r.status == 200
                batch = await r.json()
                assert batch["batch"] == "wl_b01"
                assert len(batch["ideas"]) == 2
                idea1 = batch["ideas"][0]
                assert idea1["status"] == "complete"
                assert idea1["thumb_url"] == "/api/media/workspace/01_inbox/veo_clips/wl_b01/_thumbs/idea_01.jpg"
                assert idea1["meta_hint"]["job_id"] == "A_wl_b01_idea_01"
                assert len(idea1["shots"]) == 3
                assert idea1["shots"][0]["clip_url"].endswith("idea_01_shot_1.mp4")

            # 6) /api/novel/series & /api/novel/series/midnight_mart（含动态 ep01 与 ep02）
            async with session.get(server.make_url("/api/novel/series")) as r:
                assert r.status == 200
                ns = await r.json()
                assert len(ns["series"]) == 1
                assert ns["series"][0]["series_id"] == "midnight_mart"
                assert ns["series"][0]["chapter_count"] == 2
                assert ns["series"][0]["storyboard_count"] == 2
                assert ns["series"][0]["clips_episodes"] == [1, 2]

            async with session.get(server.make_url("/api/novel/series/midnight_mart")) as r:
                assert r.status == 200
                nd = await r.json()
                assert [c["ep"] for c in nd["chapters"]] == [1, 2]
                assert [s["ep"] for s in nd["storyboards"]] == [1, 2]
                assert len(nd["storyboards"][1]["clips"]) == 1
                assert nd["storyboards"][1]["clips"][0]["filename"] == "ep02_shot_1.mp4"

            # 7) /api/render/jobs
            async with session.get(server.make_url("/api/render/jobs")) as r:
                assert r.status == 200
                rj = await r.json()
                assert len(rj["ready_jobs"]) == 1
                job0 = rj["ready_jobs"][0]
                assert job0["job_id"] == "A_wl_b01_idea_02"
                assert job0["contract_errors"] == []
                assert job0["video_url"] == "/api/media/workspace/03_ready/A_wl_b01_idea_02/video.mp4"
                assert len(job0["variants"]) == 2
                assert len(rj["processing_jobs"]) == 1
                assert rj["review_html_urls"] == ["/api/media/workspace/03_ready/review_wl_b01.html"]

            # 8) /api/publish/state（验证归档后缀解析与 ANSI 转义序列清洗）
            async with session.get(server.make_url("/api/publish/state")) as r:
                assert r.status == 200
                ps = await r.json()
                assert ps["stats"]["published_count"] == 1
                assert ps["published_jobs"][0]["dir_name"] == "A_wl_b01_idea_01__20261212T100000"
                assert ps["published_jobs"][0]["job_id"] == "A_wl_b01_idea_01"
                # 验证日志中的 ANSI 转义序列已被清洗
                failed_logs = [lg for lg in ps["logs"] if lg["status"] == "failed"]
                assert len(failed_logs) == 1
                assert "\x1b[" not in failed_logs[0]["error"]
                assert "检测到验证码弹窗" in failed_logs[0]["error"]
                assert "\x1b[" not in failed_logs[0]["extra"]["output_tail"]
                assert "DO_NOT_EXPOSE" not in json.dumps(ps, ensure_ascii=False)

    asyncio.run(_run())


# ----------------------------------------------------------------------
# 3. /api/media HTTP Range 字节流、416 边界与敏感文件 403
# ----------------------------------------------------------------------
def test_media_range_streaming_and_security_boundaries(
    isolated_cfg: ConsoleConfig, sample_mp4_bytes: bytes
) -> None:
    """验证 Range 206（正区间/后缀）、416 越界/多范围/0 字节、路径穿越与敏感文件 403。"""
    total = len(sample_mp4_bytes)
    assert total >= 20

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            media_url = server.make_url("/api/media/workspace/03_ready/A_wl_b01_idea_02/video.mp4")

            # 完整读取 200 + Accept-Ranges: bytes
            async with session.get(media_url) as r:
                assert r.status == 200
                assert r.headers.get("Accept-Ranges") == "bytes"
                assert r.headers.get("Content-Type") == "video/mp4"
                assert await r.read() == sample_mp4_bytes

            # Range: bytes=0-15 -> 206 Partial Content
            async with session.get(media_url, headers={"Range": "bytes=0-15"}) as r:
                assert r.status == 206
                assert r.headers.get("Content-Range") == f"bytes 0-15/{total}"
                assert r.headers.get("Content-Length") == "16"
                assert await r.read() == sample_mp4_bytes[:16]

            # Range: bytes=-8 -> 206 后缀范围
            async with session.get(media_url, headers={"Range": "bytes=-8"}) as r:
                assert r.status == 206
                assert r.headers.get("Content-Range") == f"bytes {total - 8}-{total - 1}/{total}"
                assert r.headers.get("Content-Length") == "8"
                assert await r.read() == sample_mp4_bytes[-8:]

            # 越界 / 多范围 / 倒置范围 -> 416
            for bad_range in (f"bytes={total + 100}-", "bytes=0-1, 2-3", "bytes=10-2", "bytes=-0"):
                async with session.get(media_url, headers={"Range": bad_range}) as r:
                    assert r.status == 416, f"Range={bad_range!r} 应返回 416"
                    assert r.headers.get("Content-Range") == f"bytes */{total}"

            # 0 字节文件：无 Range 返回 200，带 Range 返回 416
            zero_url = server.make_url("/api/media/workspace/01_inbox/zero_byte.mp4")
            async with session.get(zero_url) as r:
                assert r.status == 200
                assert r.headers.get("Content-Length") == "0"
                assert await r.read() == b""
            async with session.get(zero_url, headers={"Range": "bytes=0-0"}) as r:
                assert r.status == 416
                assert r.headers.get("Content-Range") == "bytes */0"

            # 敏感文件与路径穿越 -> 403
            forbidden_paths = [
                "/api/media/workspace/01_inbox/config.yaml",
                "/api/media/workspace/01_inbox/client_secret.json",
                "/api/media/workspace/01_inbox/token.json",
                "/api/media/workspace/01_inbox/.env",
                "/api/media/workspace/01_inbox/cookies/main.json",
                "/api/media/workspace/01_inbox/radar.html:stream",
                "/api/media/invalid_root/test.txt",
            ]
            for fpath in forbidden_paths:
                async with session.get(server.make_url(fpath)) as r:
                    assert r.status == 403, f"敏感或越界路径 {fpath} 应返回 403，实际 {r.status}"

            # 使用 encoded=True 阻止客户端预先规范化路径，真实向服务端发送 '..' 穿越请求 -> 403
            traversal_url = URL(
                str(server.make_url("/api/media/workspace/")) + "01_inbox/%2e%2e/%2e%2e/secret.txt",
                encoded=True,
            )
            async with session.get(traversal_url) as r:
                assert r.status == 403, f"编码 '..' 穿越应返回 403，实际 {r.status}"

    asyncio.run(_run())


# ----------------------------------------------------------------------
# 4. 本地 CSRF / Host / Origin / Referer / Content-Type 防护
# ----------------------------------------------------------------------
def test_local_csrf_and_content_type_protections(isolated_cfg: ConsoleConfig) -> None:
    """验证非法 Host、跨站 Origin/Referer 返回 403，非 application/json 写请求返回 415。"""

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            health_url = server.make_url("/api/health")

            # 非法 Host -> 403
            async with session.get(health_url, headers={"Host": "evil.example.com:8787"}) as r:
                assert r.status == 403
                body = await r.json()
                assert body["code"] == "FORBIDDEN_HOST"

            # 跨站 Origin -> 403
            async with session.get(health_url, headers={"Origin": "https://evil.example.com"}) as r:
                assert r.status == 403
                assert (await r.json())["code"] == "FORBIDDEN_ORIGIN"

            # 跨站 Referer -> 403
            async with session.get(health_url, headers={"Referer": "http://evil.example.com/attack"}) as r:
                assert r.status == 403
                assert (await r.json())["code"] == "FORBIDDEN_REFERER"

            # 写请求非 application/json -> 415
            async with session.patch(
                server.make_url("/api/radar/candidates"),
                data='{"updates":[]}',
                headers={"Content-Type": "text/plain"},
            ) as r:
                assert r.status == 415
                assert (await r.json())["code"] == "UNSUPPORTED_MEDIA_TYPE"

            # inbox.txt 非法行号 HTTP 422 校验
            async with session.put(
                server.make_url("/api/radar/inbox"),
                json={"content": "# ok\nhttps://example.com/1\nnot-a-valid-url\n"},
            ) as r:
                assert r.status == 422
                err = await r.json()
                assert err["code"] == "VALIDATION_ERROR"
                assert any("第 3 行" in d for d in err["details"])

    asyncio.run(_run())


# ----------------------------------------------------------------------
# 5. 异步 CLI 任务调度（radar.run / publish.run dry-run + trackA.selftest）
# ----------------------------------------------------------------------
def test_async_cli_tasks_on_isolated_workspace(isolated_cfg: ConsoleConfig) -> None:
    """验证在隔离 workspace 上触发 radar.run / publish.run(dry_run=True) / trackA.selftest 立即 202 并成功完成。"""

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            # 1) radar.run --offline-sample（即 dry_run=True）
            async with session.post(
                server.make_url("/api/tasks/run"),
                json={"action": "radar.run", "params": {"dry_run": True, "limit": 5}},
            ) as r:
                assert r.status == 202
                task_data = (await r.json())["task"]
                radar_tid = task_data["task_id"]
                assert task_data["status"] in ("queued", "running")

            radar_done, radar_lines = await _poll_task_until_done(session, server, radar_tid)
            assert radar_done["status"] == "succeeded", f"radar.run 失败: {radar_done} / {radar_lines}"
            assert radar_done["exit_code"] == 0
            assert any("[radar]" in ln for ln in radar_lines)
            # 确认产物写入的是临时隔离 workspace
            assert (isolated_cfg.inbox_dir / "radar_last_run.json").is_file()

            # 2) publish.run --dry-run
            async with session.post(
                server.make_url("/api/tasks/run"),
                json={"action": "publish.run", "params": {"dry_run": True}},
            ) as r:
                assert r.status == 202
                pub_tid = (await r.json())["task"]["task_id"]

            pub_done, pub_lines = await _poll_task_until_done(session, server, pub_tid)
            assert pub_done["status"] == "succeeded", f"publish.run dry-run 失败: {pub_done} / {pub_lines}"
            assert any("DRY-RUN" in ln for ln in pub_lines)

            # 3) trackA.selftest
            async with session.post(
                server.make_url("/api/tasks/run"),
                json={"action": "trackA.selftest", "params": {}},
            ) as r:
                assert r.status == 202
                ta_tid = (await r.json())["task"]["task_id"]

            ta_done, _ = await _poll_task_until_done(session, server, ta_tid)
            assert ta_done["status"] == "succeeded"

    asyncio.run(_run())


# ----------------------------------------------------------------------
# 6. publish.run 强制二次确认与一次性令牌防重放拦截
# ----------------------------------------------------------------------
def test_publish_run_real_confirmation_guard_and_one_time_token(
    isolated_cfg: ConsoleConfig,
) -> None:
    """验证 dry_run 非布尔 422、缺令牌/错短语/参数篡改 403，以及一次性令牌消费后防重放 403。"""

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            run_url = server.make_url("/api/tasks/run")
            token_url = server.make_url("/api/publish/confirm-token")

            # 1) dry_run="false" 或 0（非布尔）-> 422
            for bad_dry in ("false", "0", 0, "true"):
                async with session.post(
                    run_url,
                    json={"action": "publish.run", "params": {"dry_run": bad_dry}},
                ) as r:
                    assert r.status == 422, f"dry_run={bad_dry!r} 应返回 422"
                    assert (await r.json())["code"] == "VALIDATION_ERROR"

            # 2) dry_run=False 无令牌 -> 403 CONFIRM_REQUIRED
            async with session.post(
                run_url,
                json={"action": "publish.run", "params": {"dry_run": False}},
            ) as r:
                assert r.status == 403
                assert (await r.json())["code"] == "CONFIRM_REQUIRED"

            # 3) 申请确认挑战令牌（使用隔离环境里不存在的 job 别名，确保后续消费测试绝对零外网请求）
            noop_filters = {
                "platform": ["youtube"],
                "job": ["offline_noop_job"],
                "limit": 1,
                "no_move": False,
                "force": False,
            }
            async with session.post(token_url, json=noop_filters) as r:
                assert r.status == 200
                challenge = await r.json()
                token = challenge["confirm_token"]
                assert challenge["required_phrase"] == "确认真实发布"
                assert challenge["expires_in_sec"] == 120

            # 4) 错误确认短语 -> 403（且令牌尚未被错误短语消费？或被拒）
            async with session.post(
                run_url,
                json={
                    "action": "publish.run",
                    "params": {
                        **noop_filters,
                        "dry_run": False,
                        "confirm_token": token,
                        "confirm_phrase": "随便填的短语",
                    },
                },
            ) as r:
                assert r.status == 403
                assert (await r.json())["code"] == "CONFIRM_REQUIRED"

            # 5) 参数篡改（limit 从 1 改成 5）-> 403
            async with session.post(
                run_url,
                json={
                    "action": "publish.run",
                    "params": {
                        **noop_filters,
                        "limit": 5,
                        "dry_run": False,
                        "confirm_token": token,
                        "confirm_phrase": "确认真实发布",
                    },
                },
            ) as r:
                assert r.status == 403
                assert (await r.json())["code"] == "CONFIRM_REQUIRED"

            # 6) 使用完全匹配的参数 + 正确短语 + 有效令牌 -> 202 成功消费执行（空目标，零触网）
            async with session.post(
                run_url,
                json={
                    "action": "publish.run",
                    "params": {
                        **noop_filters,
                        "dry_run": False,
                        "confirm_token": token,
                        "confirm_phrase": "确认真实发布",
                    },
                },
            ) as r:
                assert r.status == 202
                tid = (await r.json())["task"]["task_id"]

            done_task, done_lines = await _poll_task_until_done(session, server, tid)
            assert done_task["status"] == "succeeded", f"受控空目标真实发布失败: {done_task} / {done_lines}"

            # 7) 同一 confirm_token 第二次重放 -> 必须返回 403（防重放）
            async with session.post(
                run_url,
                json={
                    "action": "publish.run",
                    "params": {
                        **noop_filters,
                        "dry_run": False,
                        "confirm_token": token,
                        "confirm_phrase": "确认真实发布",
                    },
                },
            ) as r:
                assert r.status == 403
                assert (await r.json())["code"] == "CONFIRM_REQUIRED"

    asyncio.run(_run())


# ----------------------------------------------------------------------
# 7. 前后端任务动作名一致性、render.from_candidates 与 publish.plan 回归测试
# ----------------------------------------------------------------------
def test_render_from_candidates_and_publish_plan_dispatch(isolated_cfg: ConsoleConfig) -> None:
    """验证 render.from_candidates 与 publish.plan 调度契约及错误动作名/缺参拦截 422。"""

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            run_url = server.make_url("/api/tasks/run")

            # 1) 错误动作名 "render.from-candidates"（连字符）必须被白名单拒绝 422
            async with session.post(
                run_url,
                json={"action": "render.from-candidates", "params": {"limit": 3}},
            ) as r:
                assert r.status == 422
                err = await r.json()
                assert err["code"] == "VALIDATION_ERROR"

            # 2) 先清空隔离环境中的勾选状态，确保 render.from_candidates 完全离线零触网执行
            async with session.patch(
                server.make_url("/api/radar/candidates"),
                json={"updates": [{"id": "bilibili_BV1demo01", "selected": False}]},
            ) as r:
                assert r.status == 200
                assert (await r.json())["selected_count"] == 0

            async with session.post(
                run_url,
                json={
                    "action": "render.from_candidates",
                    "params": {"limit": 3, "force": False, "tts": False, "copywriter": "rule"},
                },
            ) as r:
                assert r.status == 202
                rc_tid = (await r.json())["task"]["task_id"]

            rc_done, rc_lines = await _poll_task_until_done(session, server, rc_tid)
            assert rc_done["status"] == "succeeded", f"render.from_candidates 失败: {rc_done} / {rc_lines}"
            assert rc_done["exit_code"] == 0

            # 3) publish.plan 缺少 start 参数 -> 422
            async with session.post(
                run_url,
                json={"action": "publish.plan", "params": {"dry_run": True}},
            ) as r:
                assert r.status == 422
                assert (await r.json())["code"] == "VALIDATION_ERROR"

            async with session.post(
                run_url,
                json={"action": "publish.plan", "params": {"start": "   ", "dry_run": True}},
            ) as r:
                assert r.status == 422
                assert (await r.json())["code"] == "VALIDATION_ERROR"

            # 4) publish.plan 带合法 start 与 dry_run=True -> 202 并成功完成
            async with session.post(
                run_url,
                json={
                    "action": "publish.plan",
                    "params": {
                        "start": "2026-12-20T18:00:00+08:00",
                        "per_day": 2,
                        "jitter_min": 10,
                        "dry_run": True,
                    },
                },
            ) as r:
                assert r.status == 202
                pp_tid = (await r.json())["task"]["task_id"]

            pp_done, pp_lines = await _poll_task_until_done(session, server, pp_tid)
            assert pp_done["status"] == "succeeded", f"publish.plan dry-run 失败: {pp_done} / {pp_lines}"
            assert pp_done["exit_code"] == 0

    asyncio.run(_run())


def test_frontend_trigger_actions_match_backend_whitelist(isolated_cfg: ConsoleConfig) -> None:
    """静态校验前端 views/*.js 所有 triggerTask(...) 动作名均在后端白名单内，并防止已知错位回归。"""
    # 从 console/task_runner.py 的 _build_cli_spec AST 提取后端白名单动作名
    tr_path = isolated_cfg.repo_root / "console" / "task_runner.py"
    tree = ast.parse(tr_path.read_text(encoding="utf-8"))
    backend_actions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_build_cli_spec":
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Compare)
                    and isinstance(sub.left, ast.Name)
                    and sub.left.id == "action"
                    and len(sub.ops) == 1
                    and isinstance(sub.ops[0], ast.Eq)
                    and len(sub.comparators) == 1
                    and isinstance(sub.comparators[0], ast.Constant)
                    and isinstance(sub.comparators[0].value, str)
                ):
                    backend_actions.add(sub.comparators[0].value)
            break

    assert "render.from_candidates" in backend_actions
    assert "publish.plan" in backend_actions
    assert "render.from-candidates" not in backend_actions

    views_dir = isolated_cfg.static_dir / "views"
    view_files = sorted(views_dir.glob("*.js"))
    assert len(view_files) == 6

    trigger_re = re.compile(r"""triggerTask\(\s*['"]([^'"]+)['"]""")
    matched_actions: list[tuple[str, str]] = []
    for vf in view_files:
        text = vf.read_text(encoding="utf-8")
        for act in trigger_re.findall(text):
            matched_actions.append((vf.name, act))
            assert act in backend_actions, (
                f"前端 {vf.name} 调用了不在后端白名单中的动作 {act!r}（白名单: {sorted(backend_actions)}）"
            )

    assert len(matched_actions) > 0, "未在 views/*.js 中扫描到任何 triggerTask 调用"

    render_js = (views_dir / "render.js").read_text(encoding="utf-8")
    assert "render.from-candidates" not in render_js
    assert "render.from_candidates" in render_js

    publish_js = (views_dir / "publish.js").read_text(encoding="utf-8")
    assert 'startsWith("failed")' in publish_js
    assert "可空" not in publish_js
