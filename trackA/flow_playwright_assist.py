"""【可选 / 默认关闭】Flow 半自动粘贴助手（Playwright 骨架）。

⚠️ 风险提示（务必阅读）：
  * 用脚本自动化操作 Google 网页服务可能违反 Google 服务条款 / Flow 使用政策，账号存在被限流或封禁的风险；
  * 本脚本只做“把 prompt 粘贴进输入框”，默认**不点击生成**（需额外 --auto-submit），并强制最小间隔；
  * 请使用专用的浏览器 profile（--profile-dir），首次运行手动登录；不要读取/导出你的主浏览器 cookie；
  * 页面 DOM 经常改版，下面的选择器仅为示例，需按你当下的 Flow 页面自行调整（config 或命令行传入）；
  * 优先推荐使用 flow_batch_helper.html（手动逐条粘贴），稳定且零风险。

启用方式（两个条件缺一不可）：
  1) trackA/config.yaml 中设置  playwright: {enabled: true}
  2) 命令行加 --i-understand-tos
  pip install playwright && playwright install chromium

示例：
  python -m trackA.flow_playwright_assist --batch demo --profile-dir .flow_profile --limit 5
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

from .paths import load_config, prompts_dir, workspace_dir
from .pack import load_pack

FLOW_URL = "https://labs.google/fx/tools/flow"  # 以你实际访问的 Flow 地址为准
MIN_INTERVAL = 45  # 秒；强制下限，避免高频操作
# 以下选择器仅为示例，请按实际页面调整
DEFAULT_PROMPT_SELECTOR = "textarea, [contenteditable='true'][role='textbox']"
DEFAULT_SUBMIT_SELECTOR = "button:has-text('Generate'), button:has-text('生成')"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--batch", required=True)
    ap.add_argument("--profile-dir", default=".flow_profile", help="专用 Playwright 浏览器 profile 目录（首次手动登录）")
    ap.add_argument("--limit", type=int, default=5, help="本次最多处理几条（默认 5，保持保守）")
    ap.add_argument("--interval", type=int, default=90, help="每条之间的间隔秒数（不得低于 %d）" % MIN_INTERVAL)
    ap.add_argument("--prompt-selector", default=DEFAULT_PROMPT_SELECTOR)
    ap.add_argument("--submit-selector", default=DEFAULT_SUBMIT_SELECTOR)
    ap.add_argument("--auto-submit", action="store_true", help="粘贴后自动点生成（默认只粘贴，由你手动确认）")
    ap.add_argument("--i-understand-tos", action="store_true", help="确认已了解 ToS 风险")
    ap.add_argument("--state-file", help="进度文件（默认 profile-dir/<batch>_state.json）")
    a = ap.parse_args(argv)

    cfg = load_config()
    if not (cfg.get("playwright") or {}).get("enabled"):
        print("Playwright 辅助默认关闭：请在 trackA/config.yaml 设置 playwright.enabled: true（并阅读脚本头部风险提示）。")
        return 1
    if not a.i_understand_tos:
        print("缺少 --i-understand-tos：请确认你已了解自动化可能违反 Google ToS 的风险。")
        return 1
    interval = max(a.interval, MIN_INTERVAL)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("未安装 playwright：pip install playwright && playwright install chromium")
        return 1

    ws = workspace_dir(cfg=cfg)
    pack = load_pack(a.batch, ws)
    state_path = Path(a.state_file) if a.state_file else Path(a.profile_dir) / f"{pack['batch']}_state.json"
    done = set(json.loads(state_path.read_text(encoding="utf-8"))) if state_path.exists() else set()
    todo = [(i, s) for i in pack["ideas"] for s in i["shots"] if f"{i['id']}_shot_{s['n']}" not in done][: a.limit]
    if not todo:
        print("没有待处理的镜头。")
        return 0

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(a.profile_dir, headless=False, viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(FLOW_URL)
        input("请在打开的浏览器中登录并进入 Flow 项目页（比例设 9:16），完成后回车继续...")
        for k, (idea, shot) in enumerate(todo, 1):
            key = f"{idea['id']}_shot_{shot['n']}"
            print(f"[{k}/{len(todo)}] {key}")
            box = page.locator(a.prompt_selector).first
            box.click()
            box.fill(shot["prompt"])  # 对 contenteditable 若 fill 无效，可改为 page.keyboard.insert_text
            if a.auto_submit:
                page.locator(a.submit_selector).first.click()
            else:
                input("  已粘贴。请手动检查并点击生成，然后回车继续下一条...")
            done.add(key)
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(sorted(done)), encoding="utf-8")
            if k < len(todo):
                wait = interval + random.uniform(0, interval * 0.3)
                print(f"  等待 {wait:.0f}s（限速）...")
                time.sleep(wait)
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
