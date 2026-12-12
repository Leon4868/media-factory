"""X.com (Twitter) Patchright 工作进程（运行在 publish/.venv_sau 内）。

支持两个子命令：
  login  --cookie <path> [--timeout 300]
  post   --cookie <path> --video <mp4> --text <tweet_text> [--headless]
走系统/环境变量代理（绝不加 --no-proxy-server，因为 X.com 为海外站点）。
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import os
import sys
from pathlib import Path

from patchright.async_api import async_playwright


def _find_chrome_exe() -> str | None:
    patterns = [
        os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-*\chrome-win*\chrome.exe"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for pat in patterns:
        hits = glob.glob(pat)
        if hits:
            return hits[0]
    return None


def _proxy_config() -> dict | None:
    url = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("https_proxy") or os.environ.get("http_proxy")
    if url:
        return {"server": url}
    return None


async def cmd_login(cookie_path: Path, timeout_sec: int) -> int:
    exe = _find_chrome_exe()
    proxy = _proxy_config()
    cookie_path.parent.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        launch_kw: dict = {"headless": False}
        if exe:
            launch_kw["executable_path"] = exe
        if proxy:
            launch_kw["proxy"] = proxy
        browser = await p.chromium.launch(**launch_kw)
        context = await browser.new_context(viewport={"width": 1280, "height": 860})
        page = await context.new_page()
        await page.goto("https://x.com/i/flow/login", wait_until="domcontentloaded", timeout=60000)
        print("请在弹出的浏览器窗口中登录 X.com，登录成功后将自动保存 Cookie...", flush=True)
        elapsed = 0
        logged_in = False
        while elapsed < timeout_sec:
            await asyncio.sleep(2)
            elapsed += 2
            cookies = await context.cookies("https://x.com")
            has_auth = any(c.get("name") == "auth_token" and c.get("value") for c in cookies)
            if has_auth and ("/home" in page.url or "x.com" in page.url and "/login" not in page.url):
                try:
                    if await page.locator('[data-testid="SideNav_NewTweet_Button"]').count() > 0:
                        logged_in = True
                        break
                except Exception:  # noqa: BLE001
                    pass
                if "/home" in page.url:
                    logged_in = True
                    break
        if not logged_in:
            print(f"等待 X.com 登录超时（>{timeout_sec}s）", file=sys.stderr, flush=True)
            await browser.close()
            return 1
        await context.storage_state(path=str(cookie_path))
        print(f"X.com 登录成功，Cookie 已保存: {cookie_path}", flush=True)
        await browser.close()
        return 0


async def cmd_check(cookie_path: Path) -> int:
    if not cookie_path.is_file():
        print("invalid (cookie missing)")
        return 1
    exe = _find_chrome_exe()
    proxy = _proxy_config()
    async with async_playwright() as p:
        launch_kw: dict = {"headless": True}
        if exe:
            launch_kw["executable_path"] = exe
        if proxy:
            launch_kw["proxy"] = proxy
        browser = await p.chromium.launch(**launch_kw)
        context = await browser.new_context(storage_state=str(cookie_path))
        page = await context.new_page()
        await page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=45000)
        try:
            await page.locator('[data-testid="SideNav_NewTweet_Button"], [data-testid="tweetTextarea_0"]').first.wait_for(state="visible", timeout=25000)
            ok = "/login" not in page.url
        except Exception:  # noqa: BLE001
            ok = "/home" in page.url and "/login" not in page.url
        await browser.close()
        print("valid" if ok else "invalid")
        return 0 if ok else 1


async def cmd_post(cookie_path: Path, video_path: Path, text: str, headless: bool) -> int:
    if not cookie_path.is_file():
        print(f"缺少 X.com Cookie: {cookie_path}", file=sys.stderr)
        return 2
    exe = _find_chrome_exe()
    proxy = _proxy_config()
    async with async_playwright() as p:
        launch_kw: dict = {"headless": headless}
        if exe:
            launch_kw["executable_path"] = exe
        if proxy:
            launch_kw["proxy"] = proxy
        browser = await p.chromium.launch(**launch_kw)
        context = await browser.new_context(storage_state=str(cookie_path), viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        await page.goto("https://x.com/compose/post", wait_until="domcontentloaded", timeout=60000)
        box = page.locator('[data-testid="tweetTextarea_0"]').first
        try:
            await box.wait_for(state="visible", timeout=35000)
        except Exception:  # noqa: BLE001
            if "/login" in page.url:
                print("X.com 登录态已失效，请重新运行: python -m publish login x --account main", file=sys.stderr)
                await browser.close()
                return 2
            raise

        # 1. 上传视频
        file_input = page.locator('input[data-testid="fileInput"], input[type="file"]').first
        await file_input.set_input_files(str(video_path))
        print(f"已选择视频文件: {video_path.name}，等待 X 处理上传...", flush=True)

        # 2. 填写英文推文文案
        await box.click()
        await page.keyboard.insert_text(text)

        # 3. 等待视频上传完成（发推按钮可点击且不再显示百分比/Uploading）
        post_btn = page.locator('[data-testid="tweetButton"], [data-testid="tweetButtonInline"]').first
        ready = False
        for _ in range(90):
            await asyncio.sleep(2)
            try:
                disabled = await post_btn.get_attribute("aria-disabled")
                uploading = await page.get_by_text("Uploading", exact=False).count()
                if disabled != "true" and uploading == 0:
                    # 确认视频预览已挂上
                    has_media = await page.locator('[data-testid="attachments"], video').count()
                    if has_media > 0:
                        ready = True
                        break
            except Exception:  # noqa: BLE001
                pass
        if not ready:
            shot = cookie_path.parent / "x_post_timeout.png"
            try:
                await page.screenshot(path=str(shot), full_page=True)
            except Exception:  # noqa: BLE001
                pass
            print(f"等待 X.com 视频上传就绪超时（截图: {shot}）", file=sys.stderr)
            await browser.close()
            return 1

        # 4. 点击发布（先尝试 force click，再兜底 Ctrl+Enter 原生发推快捷键，规避引导遮罩层拦截）
        try:
            await post_btn.click(force=True, timeout=15000)
        except Exception:  # noqa: BLE001
            await box.click(force=True)
            await page.keyboard.press("Control+Enter")
        await page.wait_for_timeout(8000)
        await context.storage_state(path=str(cookie_path))
        print("X_POST_SUCCESS", flush=True)
        await browser.close()
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("login")
    p1.add_argument("--cookie", required=True)
    p1.add_argument("--timeout", type=int, default=300)
    p2 = sub.add_parser("check")
    p2.add_argument("--cookie", required=True)
    p3 = sub.add_parser("post")
    p3.add_argument("--cookie", required=True)
    p3.add_argument("--video", required=True)
    p3.add_argument("--text", required=True)
    p3.add_argument("--headless", action="store_true")
    a = ap.parse_args()
    if a.cmd == "login":
        return asyncio.run(cmd_login(Path(a.cookie), a.timeout))
    if a.cmd == "check":
        return asyncio.run(cmd_check(Path(a.cookie)))
    return asyncio.run(cmd_post(Path(a.cookie), Path(a.video), a.text, a.headless))


if __name__ == "__main__":
    sys.exit(main())
