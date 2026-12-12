"""真实子进程拉起 python -m console 的端到端（E2E）全链路离线验收测试。"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp

from console.tests.conftest import REPO_ROOT, populate_isolated_env
from console.validators import validate_candidates
from publish.config import load_config as load_publish_config
from publish.models import load_job as load_publish_job
from publish.models import validate_job as publish_validate_job


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_for_health(
    session: aiohttp.ClientSession,
    base_url: str,
    proc: subprocess.Popen[str],
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_err: str = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, _ = proc.communicate(timeout=2)
            raise AssertionError(f"控制台子进程提前退出 (code={proc.returncode}): {out}")
        try:
            async with session.get(f"{base_url}/api/health") as resp:
                if resp.status == 200:
                    return await resp.json()
        except aiohttp.ClientError as exc:
            last_err = str(exc)
        await asyncio.sleep(0.15)
    raise AssertionError(f"等待控制台健康检查超时: {last_err}")


async def _poll_e2e_task(
    session: aiohttp.ClientSession,
    base_url: str,
    task_id: str,
    timeout_sec: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    after_line = 0
    while time.monotonic() < deadline:
        async with session.get(f"{base_url}/api/tasks/{task_id}?after_line={after_line}") as resp:
            assert resp.status == 200
            data = await resp.json()
            after_line = int(data["next_line"])
            task = data["task"]
            if task["status"] in ("succeeded", "failed", "cancelled"):
                return task
        await asyncio.sleep(0.15)
    raise AssertionError(f"E2E 任务 {task_id} 超时未完成")


def test_e2e_console_subprocess_full_workflow(tmp_path: Path) -> None:
    """拉起真实控制台子进程并走完：健康检查→静态与6视图→写回校验→Range流→干跑任务→外发拦截→优雅退出。"""
    env_paths = populate_isolated_env(tmp_path)
    tmp_ws = env_paths["workspace"]
    tmp_assets = env_paths["assets"]
    port = _pick_free_port()
    base_url = f"http://127.0.0.1:{port}"

    # 记录测试前后 console/_logs 差异，测试结束清理本次生成的日志残留
    logs_dir = REPO_ROOT / "console" / "_logs"
    existing_logs = set(logs_dir.glob("*.log")) if logs_dir.is_dir() else set()

    sub_env = dict(os.environ)
    sub_env["MEDIA_FACTORY_NO_BROWSER"] = "1"
    sub_env["PYTHONUTF8"] = "1"
    sub_env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "console",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workspace",
            str(tmp_ws),
            "--assets",
            str(tmp_assets),
            "--no-browser",
        ],
        cwd=str(REPO_ROOT),
        env=sub_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        async def _flow() -> None:
            async with aiohttp.ClientSession() as session:
                # 1. 健康检查
                health = await _wait_for_health(session, base_url, proc)
                assert health["status"] == "ok"
                assert Path(health["workspace_dir"]).resolve() == tmp_ws.resolve()

                # 2. 主页与全部 6 个视图 JS 可访问
                for path in (
                    "/",
                    "/static/app.js",
                    "/static/views/overview.js",
                    "/static/views/radar.js",
                    "/static/views/trackA.js",
                    "/static/views/novel.js",
                    "/static/views/render.js",
                    "/static/views/publish.js",
                ):
                    async with session.get(f"{base_url}{path}") as r:
                        assert r.status == 200, f"GET {path} 失败: {r.status}"

                # 3. 勾选 candidates 并校验写回保真
                async with session.patch(
                    f"{base_url}/api/radar/candidates",
                    json={"updates": [{"id": "youtube_demo02", "selected": True}]},
                ) as r:
                    assert r.status == 200
                    assert (await r.json())["selected_count"] == 2

                saved_cands = json.loads((tmp_ws / "01_inbox" / "candidates.json").read_text(encoding="utf-8"))
                assert validate_candidates(saved_cands) == []
                assert saved_cands[0]["custom_preserve"] == {"origin_rank": 1, "note": "保留未知扩展字段"}

                # 4. 编辑 inbox.txt 并验证写回
                inbox_text = "# E2E 测试链接\nhttps://www.youtube.com/shorts/e2e_test_1\n"
                async with session.put(f"{base_url}/api/radar/inbox", json={"content": inbox_text}) as r:
                    assert r.status == 200
                    assert (await r.json())["url_count"] == 1
                async with session.get(f"{base_url}/api/radar") as r:
                    assert r.status == 200
                    rad = await r.json()
                    assert rad["inbox"]["exists"] is True
                    assert rad["inbox"]["url_count"] == 1

                # 5. 编辑 03_ready meta.json 并通过 publish.models.validate_job 交叉校验
                job_dir = tmp_ws / "03_ready" / "A_wl_b01_idea_02"
                meta_obj = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
                edited_meta = copy.deepcopy(meta_obj)
                edited_meta["title_zh"] = "E2E 端到端修改后的中文标题"
                async with session.put(
                    f"{base_url}/api/render/ready/A_wl_b01_idea_02/meta",
                    json={"meta": edited_meta},
                ) as r:
                    assert r.status == 200
                    assert (await r.json())["ok"] is True

                pub_report = publish_validate_job(load_publish_job(job_dir), load_publish_config())
                assert pub_report.ok is True, f"meta 写回后未通过 publish 校验: {pub_report.all_errors()}"

                # 6. Range 206 视频流抽检
                async with session.get(
                    f"{base_url}/api/media/workspace/03_ready/A_wl_b01_idea_02/video.mp4",
                    headers={"Range": "bytes=0-15"},
                ) as r:
                    assert r.status == 206
                    assert len(await r.read()) == 16

                # 7. 触发 radar.run --offline-sample（dry_run=True）
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={"action": "radar.run", "params": {"dry_run": True, "limit": 3}},
                ) as r:
                    assert r.status == 202
                    radar_tid = (await r.json())["task"]["task_id"]
                radar_done = await _poll_e2e_task(session, base_url, radar_tid)
                assert radar_done["status"] == "succeeded"

                # 8. 触发 publish.run --dry-run
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={"action": "publish.run", "params": {"dry_run": True}},
                ) as r:
                    assert r.status == 202
                    pub_tid = (await r.json())["task"]["task_id"]
                pub_done = await _poll_e2e_task(session, base_url, pub_tid)
                assert pub_done["status"] == "succeeded"

                # 9. 验证真实外发无令牌拦截 403，且参数篡改拦截 403
                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={"action": "publish.run", "params": {"dry_run": False}},
                ) as r:
                    assert r.status == 403
                    assert (await r.json())["code"] == "CONFIRM_REQUIRED"

                async with session.post(
                    f"{base_url}/api/publish/confirm-token",
                    json={"job": ["A_wl_b01_idea_02"]},
                ) as r:
                    assert r.status == 200
                    token = (await r.json())["confirm_token"]

                async with session.post(
                    f"{base_url}/api/tasks/run",
                    json={
                        "action": "publish.run",
                        "params": {
                            "job": ["A_wl_b01_idea_02"],
                            "limit": 2,
                            "dry_run": False,
                            "confirm_token": token,
                            "confirm_phrase": "确认真实发布",
                        },
                    },
                ) as r:
                    assert r.status == 403
                    assert (await r.json())["code"] == "CONFIRM_REQUIRED"

        asyncio.run(_flow())
    finally:
        # 优雅关闭子进程
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        if proc.stdout:
            proc.stdout.close()

        # 清理本次 E2E 在 console/_logs 中产生的测试日志，保持仓库干净
        if logs_dir.is_dir():
            for lf in logs_dir.glob("*.log"):
                if lf not in existing_logs:
                    try:
                        lf.unlink()
                    except OSError:
                        pass

    # 确认临时工作区无 .tmp 原子写残留文件
    leftover_tmps = list(tmp_ws.rglob("*.tmp"))
    assert leftover_tmps == [], f"发现未清理临时文件: {leftover_tmps}"
