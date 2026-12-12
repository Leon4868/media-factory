"""抖音上传诊断脚本（只上传到草稿态预览，不填标题、不点发布）。

用法（在项目根目录，用上游 venv）：
  publish\\.venv_sau\\Scripts\\python.exe publish\\tools\\douyin_upload_debug.py ^
      --file workspace\\03_ready\\pipeline_test_01\\video.mp4 --out <截图/日志目录> [--headed] [--proxy-mode direct|system]

做的事：复用 publish/cookies/douyin/<account>.json 打开发布页 → set_input_files 上传视频 →
记录所有 requestfailed / 状态码>=400 / 上传相关域名的请求 → 出现「上传失败」或「重新上传」或超时后截图并输出 JSON 报告。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UPLOAD_HINTS = ("upload", "vod", "tos", "imagex", "video", "bytevcloud", "snssdk", "applyupload", "commitupload")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--account", default="main")
    ap.add_argument("--out", required=True)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--proxy-mode", choices=["direct", "system"], default="direct")
    ap.add_argument("--timeout", type=int, default=150)
    ap.add_argument("--tag", default="run")
    ap.add_argument("--bypass-csp", action="store_true", help="context 级 bypass_csp=True")
    ap.add_argument("--no-stealth", action="store_true", help="不注入 stealth.min.js（add_init_script）")
    args = ap.parse_args()

    from patchright.async_api import async_playwright

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cookie = ROOT / "publish" / "cookies" / "douyin" / f"{args.account}.json"
    stealth = ROOT / "vendor" / "social-auto-upload" / "utils" / "stealth.min.js"
    events: list[dict] = []
    t0 = time.time()

    def rec(kind: str, **kw) -> None:
        kw.update(kind=kind, t=round(time.time() - t0, 1))
        events.append(kw)

    launch_args = ["--no-sandbox", "--disable-blink-features=AutomationControlled"]
    if args.proxy_mode == "direct":
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(k, None)
        launch_args.append("--no-proxy-server")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not args.headed, channel="chromium", args=launch_args)
        ctx = await browser.new_context(storage_state=str(cookie), permissions=["geolocation"],
                                        bypass_csp=args.bypass_csp)
        if stealth.is_file() and not args.no_stealth:
            await ctx.add_init_script(path=str(stealth))
        page = await ctx.new_page()

        def interesting(url: str) -> bool:
            u = url.lower()
            return any(h in u for h in UPLOAD_HINTS) and not u.endswith((".js", ".css", ".png", ".svg", ".woff2"))

        async def on_response(resp):
            url = resp.url
            if resp.request.resource_type == "document":
                try:
                    hdrs = await resp.all_headers()
                except Exception:  # noqa: BLE001
                    hdrs = {}
                rec("document", status=resp.status, url=url[:200],
                    csp={k: v[:400] for k, v in hdrs.items() if "content-security" in k})
            if resp.status >= 400 or interesting(url):
                body = ""
                if resp.status >= 400 or "apply" in url.lower() or "commit" in url.lower():
                    try:
                        body = (await resp.text())[:800]
                    except Exception as exc:  # noqa: BLE001
                        body = f"<no body {exc!r}>"
                rec("response", status=resp.status, method=resp.request.method, url=url[:300], body=body)

        page.on("response", lambda r: asyncio.ensure_future(on_response(r)))
        page.on("requestfailed", lambda r: rec("requestfailed", method=r.method, url=r.url[:300], failure=r.failure))
        page.on("console", lambda m: rec("console", type=m.type, text=m.text[:300]) if m.type in ("error", "warning") else None)

        await page.goto("https://creator.douyin.com/creator-micro/content/upload", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(3000)
        rec("info", url=page.url)
        inp = page.locator("input.upload-btn-input, div[class^='container'] input[accept]").first
        await inp.wait_for(state="attached", timeout=60000)
        await inp.set_input_files(str(Path(args.file).resolve()))
        rec("info", msg="file set")

        result = "timeout"
        deadline = time.time() + args.timeout
        while time.time() < deadline:
            await asyncio.sleep(2)
            if await page.locator('[class^="long-card"] div:has-text("重新上传")').count():
                result = "uploaded"
                break
            if await page.locator('div.progress-div > div:has-text("上传失败")').count():
                result = "failed"
                break
        rec("info", result=result, url=page.url)
        await page.screenshot(path=str(out / f"douyin_{args.tag}_{result}.png"), full_page=True)
        try:
            txt = await page.locator("div.progress-div").first.inner_text(timeout=2000)
            rec("info", progress_text=txt[:500])
        except Exception:  # noqa: BLE001
            pass
        await ctx.close()
        await browser.close()

    report = out / f"douyin_{args.tag}_net.json"
    report.write_text(json.dumps(events, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"result": result, "report": str(report), "events": len(events)}, ensure_ascii=False))
    return 0 if result == "uploaded" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
