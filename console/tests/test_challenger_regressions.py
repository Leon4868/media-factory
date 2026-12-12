"""Gate 2 对抗探测最小可复现回归测试集（独立离线运行，绝不修改真实工作区）。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiohttp
from aiohttp.test_utils import TestServer

from console.config import ConsoleConfig
from console.server import create_app
from console.services import ConsoleService


def test_regression_windows_trailing_dot_sensitive_bypass(isolated_cfg: ConsoleConfig) -> None:
    """回归用例 1：Windows 下路径尾部点号/空格组合不得绕过敏感文件黑名单拦截。"""
    inbox_dir = isolated_cfg.inbox_dir
    (inbox_dir / "config.yaml").write_text("api_key: SECRET_YAML_VALUE\n", encoding="utf-8")
    (inbox_dir / "private.pem").write_text("-----BEGIN PRIVATE KEY-----\nSECRET\n", encoding="utf-8")
    (inbox_dir / "cookies" / "youtube").mkdir(parents=True, exist_ok=True)
    (inbox_dir / "cookies" / "youtube" / "main.json").write_text(
        '{"cookie": "SECRET_COOKIE_VALUE"}\n',
        encoding="utf-8",
    )

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            bypass_paths = [
                "/api/media/workspace/01_inbox/config.yaml.",
                "/api/media/workspace/01_inbox/config.yaml..",
                "/api/media/workspace/01_inbox/config.yaml.%20",
                "/api/media/workspace/01_inbox/private.pem.",
                "/api/media/workspace/01_inbox/cookies./youtube/main.json",
            ]
            for rel_url in bypass_paths:
                async with session.get(server.make_url(rel_url)) as resp:
                    body = await resp.text()
                    assert resp.status == 403, (
                        f"敏感路径变体 {rel_url} 绕过了安全拦截，期望 403，实际 {resp.status}，响应体: {body[:120]!r}"
                    )

    asyncio.run(_run())


def test_regression_concurrent_read_write_no_permission_error(isolated_cfg: ConsoleConfig) -> None:
    """回归用例 2：Windows 下读写高并发不得触发 PermissionError (WinError 5) 或丢失更新。"""
    service = ConsoleService(isolated_cfg)

    # 在隔离的 candidates.json 中准备 30 条带扩展字段的记录
    cpath = isolated_cfg.inbox_dir / "candidates.json"
    orig_items = json.loads(cpath.read_text(encoding="utf-8"))
    template = orig_items[0]
    bulk_items = []
    for i in range(30):
        item = json.loads(json.dumps(template))
        item["id"] = f"race_{i:02d}"
        item["selected"] = False
        item["custom_ext"] = f"keep_{i:02d}"
        bulk_items.append(item)
    service.put_candidates(bulk_items)

    ready_dirs = [p for p in isolated_cfg.ready_dir.iterdir() if p.is_dir() and (p / "meta.json").is_file()]
    assert ready_dirs, "隔离夹具应至少包含 1 个 ready job"
    job_id = ready_dirs[0].name

    async def _run() -> None:
        # 场景 A：30 个并发 patch_candidates 写 + 30 个并发 get_radar_data 读
        async def write_cand(i: int) -> None:
            await asyncio.to_thread(
                service.patch_candidates,
                [{"id": f"race_{i:02d}", "selected": True, "route": "cn_to_overseas"}],
            )

        async def read_cand() -> None:
            data = await asyncio.to_thread(service.get_radar_data)
            assert data["total"] == 30

        res_a = await asyncio.gather(
            *[write_cand(i) for i in range(30)],
            *[read_cand() for _ in range(30)],
            return_exceptions=True,
        )
        errs_a = [r for r in res_a if isinstance(r, Exception)]
        assert not errs_a, f"candidates 并发读写出现异常: {errs_a[:3]!r}"

        final_cands = json.loads(cpath.read_text(encoding="utf-8"))
        assert sum(1 for c in final_cands if c["selected"] is True) == 30
        assert all(c.get("custom_ext") == f"keep_{i:02d}" for i, c in enumerate(final_cands))

        # 场景 B：20 个并发 update_ready_meta 写 + 20 个并发 get_render_jobs 读
        async def write_meta(i: int) -> None:
            await asyncio.to_thread(
                service.update_ready_meta,
                job_id,
                {"title_en": f"Concurrent EN {i}", "title_zh": f"并发标题 {i}"},
            )

        async def read_meta() -> None:
            res = await asyncio.to_thread(service.get_render_jobs)
            assert len(res["ready_jobs"]) >= 1

        res_b = await asyncio.gather(
            *[write_meta(i) for i in range(20)],
            *[read_meta() for _ in range(20)],
            return_exceptions=True,
        )
        errs_b = [r for r in res_b if isinstance(r, Exception)]
        assert not errs_b, f"meta.json 并发读写出现异常: {errs_b[:3]!r}"

        # 场景 C：20 个并发 put_inbox 写 + 20 个并发 get_radar_data 读
        async def write_inbox(i: int) -> None:
            await asyncio.to_thread(service.put_inbox, f"# concurrent {i}\nhttps://example.com/{i}\n")

        res_c = await asyncio.gather(
            *[write_inbox(i) for i in range(20)],
            *[read_cand() for _ in range(20)],
            return_exceptions=True,
        )
        errs_c = [r for r in res_c if isinstance(r, Exception)]
        assert not errs_c, f"inbox.txt 并发读写出现异常: {errs_c[:3]!r}"

    asyncio.run(_run())


def test_challenger_publish_replay_and_dry_run_boundaries(isolated_cfg: ConsoleConfig) -> None:
    """验证 Publish 高并发重放攻击拦截、dry_run 非布尔边界及 CLI 选项注入防御。"""

    async def _run() -> None:
        app = create_app(isolated_cfg)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            # 1. dry_run 非布尔值必须全部被 422 拦截
            for bad_val in (0, 1, "false", "0", "true", [], {}):
                async with session.post(
                    server.make_url("/api/tasks/run"),
                    json={"action": "publish.run", "params": {"dry_run": bad_val}},
                ) as resp:
                    assert resp.status == 422, f"dry_run={bad_val!r} 应返回 422，实际 {resp.status}"

            # 2. 申请一次 confirm_token（限定不存在的 offline_noop_job，100% 不触碰真实凭据与外网）
            noop_filters = {
                "platform": ["youtube"],
                "job": ["offline_noop_job"],
                "limit": 1,
                "no_move": False,
                "force": False,
            }
            async with session.post(server.make_url("/api/publish/confirm-token"), json=noop_filters) as resp:
                assert resp.status == 200
                tok_payload = await resp.json()
                assert tok_payload["summary"]["target_count"] == 0
                token = tok_payload["confirm_token"]

            async def fire_real_publish() -> tuple[int, dict]:
                async with session.post(
                    server.make_url("/api/tasks/run"),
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
                    return r.status, await r.json()

            results = await asyncio.gather(*[fire_real_publish() for _ in range(4)])
            statuses = [st for st, _ in results]
            assert statuses.count(202) == 1, f"并发重放应恰好放行 1 次，实际状态: {statuses}"
            assert all(s in (202, 403, 409) for s in statuses)

            # 等待受理的无害任务走到终态 succeeded，再验证二次重放必被 403 拦截
            accepted_task_id = next(body["task"]["task_id"] for st, body in results if st == 202)
            deadline = asyncio.get_running_loop().time() + 20.0
            final_status = ""
            while asyncio.get_running_loop().time() < deadline:
                async with session.get(server.make_url(f"/api/tasks/{accepted_task_id}?after_line=0")) as tr:
                    assert tr.status == 200
                    tdata = await tr.json()
                    final_status = tdata["task"]["status"]
                    if final_status in ("succeeded", "failed", "cancelled"):
                        break
                await asyncio.sleep(0.1)
            assert final_status == "succeeded", f"offline_noop_job 应正常结束，实际状态: {final_status}"

            replay_status, replay_body = await fire_real_publish()
            assert replay_status == 403, f"任务完成后重放同一 token 必须返回 403，实际: {replay_status}"
            assert replay_body.get("code") == "CONFIRM_REQUIRED"

            # 3. 选项注入必须被 422 拦截
            for action, params in (
                ("render.concat", {"clips": ["01_inbox/candidates.json"], "hook": "-version"}),
                ("render.concat", {"clips": ["01_inbox/candidates.json"], "hook": "a\nb"}),
                ("trackA.ingest", {"batch": "wl_b01", "clips_dir": "-h"}),
                ("radar.run", {"sources": ["invalid_src"]}),
            ):
                async with session.post(
                    server.make_url("/api/tasks/run"),
                    json={"action": action, "params": params},
                ) as resp:
                    assert resp.status == 422, f"{action} 恶意参数 {params!r} 应被 422 拦截"

    asyncio.run(_run())
