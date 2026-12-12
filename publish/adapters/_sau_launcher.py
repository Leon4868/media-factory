"""social-auto-upload 启动器（wrapper 级 patch，不修改 vendor 源码）。

由 publish 通过 `<sau_python> _sau_launcher.py <sau CLI 参数...>` 调用，运行在 *上游依赖所在的 venv* 里，
所以这里不能 import publish.*，只用标准库。

做三件事（均在 import 上游模块之前/之后用 monkey-patch 完成）：
  1. conf 垫片：上游所有模块 `from conf import ...`，但仓库里只有 conf.example.py。
     这里用 conf.example.py 的值生成一个 `conf` 模块并把 BASE_DIR 指到 publish/_runtime/sau，
     于是上游产生的 verify_code.txt / debug 截图 / qrcode.png 等不会弄脏 vendor 目录。
  2. cookie 路径重定向：上游固定为 <BASE_DIR>/cookies/<平台>_<账号>.json，
     这里替换 resolve_account_file，改为 publish/cookies/<平台>/<账号>.json。
  3. AI 声明 patch：上游对抖音 / 视频号 / 小红书把声明写死（抖音写死「内容由AI生成」、
     视频号写死「含AI生成内容」、小红书写死「来源转载」），与 meta.ai_generated 无关。
     这里按环境变量 PUBLISH_AI=1/0 改成「ai_generated=true 才声明 AI；false 则不声明」。

环境变量（由 publish/adapters/domestic.py 设置）：
  PUBLISH_SAU_VENDOR   上游仓库目录
  PUBLISH_SAU_RUNTIME  运行时目录（作为 conf.BASE_DIR 与 cwd）
  PUBLISH_COOKIES_DIR  cookie 根目录（publish/cookies）
  PUBLISH_SAU_CONF     JSON，覆盖 conf 里的项（LOCAL_CHROME_PATH、YT_PROXY …）
  PUBLISH_AI           "1" / "0" / 空；空=不 patch，保持上游默认行为
  PUBLISH_DOUYIN_DECL / PUBLISH_TENCENT_LABEL / PUBLISH_XHS_AI_LABEL  声明文案

另有：4. 国内直连（PUBLISH_DOMESTIC_DIRECT）；5. context 默认 bypass_csp=True（PUBLISH_BYPASS_CSP=0 关闭，
修复 patchright 注入脚本改写 CSP 导致抖音 blob Worker 分片上传失败）；6. 抖音上传失败重试上限
（PUBLISH_DOUYIN_MAX_UPLOAD_RETRY，默认 3，超限退出码 3）；7. 短信验证码等待超时
（PUBLISH_DOUYIN_SMS_TIMEOUT，默认 600 秒，超时退出码 3）。

特殊参数：`--selfcheck` 只应用垫片和 patch 并输出 JSON 报告，不执行任何上传。
"""
from __future__ import annotations

import json
import os
import re
import runpy
import sys
import types
from pathlib import Path

VENDOR = Path(os.environ.get("PUBLISH_SAU_VENDOR", "")).resolve()
RUNTIME = Path(os.environ.get("PUBLISH_SAU_RUNTIME", ".")).resolve()
COOKIES = Path(os.environ.get("PUBLISH_COOKIES_DIR", "cookies")).resolve()
AI_MODE = os.environ.get("PUBLISH_AI", "")          # "1" / "0" / ""
REPORT: dict[str, str] = {}                           # patch 名 -> 结果


def wlog(msg: str) -> None:
    """统一前缀，便于 publish 从子进程输出里解析。"""
    print(f"[publish-wrapper] {msg}", file=sys.stderr, flush=True)


def safe_name(value: str) -> str:
    """须与 publish.models.safe_name 保持一致。"""
    cleaned = re.sub(r"[^\w\-\.]+", "_", value, flags=re.UNICODE).strip("._")
    if not cleaned:
        raise ValueError(f"非法的账号名: {value!r}")
    return cleaned


# ------------------------------------------------------------------ 1. conf 垫片
def install_conf_shim() -> None:
    example = VENDOR / "conf.example.py"
    if not example.is_file():
        raise SystemExit(f"[publish-wrapper] 找不到 {example}，请确认已 clone vendor/social-auto-upload")
    values = runpy.run_path(str(example))
    mod = types.ModuleType("conf")
    for key, val in values.items():
        if not key.startswith("__"):
            setattr(mod, key, val)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    (RUNTIME / "cookies").mkdir(exist_ok=True)       # 上游 uploader/__init__ 会在其下建子目录（不带 parents）
    # 上游按 BASE_DIR/utils/stealth.min.js 读取反检测脚本，BASE_DIR 被重定向后需把它同步过去
    stealth_src = VENDOR / "utils" / "stealth.min.js"
    if stealth_src.is_file():
        (RUNTIME / "utils").mkdir(exist_ok=True)
        stealth_dst = RUNTIME / "utils" / "stealth.min.js"
        if not stealth_dst.is_file() or stealth_dst.stat().st_size != stealth_src.stat().st_size:
            stealth_dst.write_bytes(stealth_src.read_bytes())
    mod.BASE_DIR = RUNTIME
    overrides = json.loads(os.environ.get("PUBLISH_SAU_CONF") or "{}")
    for key, val in overrides.items():
        setattr(mod, key, val)
    sys.modules["conf"] = mod
    REPORT["conf_shim"] = f"ok BASE_DIR={RUNTIME}"


# ------------------------------------------------------------------ 2. cookie 路径
def patch_cookie_paths() -> None:
    import sau_commands.arguments as arguments

    def resolve_account_file(platform: str, account_name: str) -> Path:
        path = COOKIES / platform / f"{safe_name(account_name)}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    arguments.resolve_account_file = resolve_account_file
    REPORT["cookie_paths"] = f"ok -> {COOKIES}/<platform>/<account>.json"


# ------------------------------------------------------------------ 3. AI 声明
def _owner(cls: type, name: str) -> type | None:
    for klass in cls.__mro__:
        if name in klass.__dict__:
            return klass
    return None


def _patch_method(cls: type, name: str, make) -> bool:
    """在方法的实际定义类上替换；make(orig) 返回新函数。找不到则返回 False。"""
    owner = _owner(cls, name)
    if owner is None:
        return False
    setattr(owner, name, make(owner.__dict__[name]))
    return True


def patch_ai_declaration() -> None:
    if AI_MODE not in ("0", "1"):
        REPORT["ai_declaration"] = "skipped (PUBLISH_AI 未设置，保持上游默认行为)"
        return
    ai = AI_MODE == "1"

    # ---- 抖音：自主声明 ----
    try:
        from uploader.douyin_uploader.main import DouYinVideo

        decl = os.environ.get("PUBLISH_DOUYIN_DECL", "内容由AI生成")

        def make_douyin(orig):
            async def apply_self_declaration(self, page):
                if not ai:
                    wlog("AI_DECLARATION=skipped platform=douyin reason=ai_generated=false")
                    return
                self.declaration = decl           # 覆盖上游写死值，保证与配置一致
                await orig(self, page)            # 失败时上游会抛错并拒绝发布（更安全）
                wlog("AI_DECLARATION=confirmed platform=douyin")
            return apply_self_declaration

        ok = _patch_method(DouYinVideo, "apply_self_declaration", make_douyin)
        REPORT["douyin_ai"] = "patched" if ok else "MISSING apply_self_declaration（上游已变更）"
    except Exception as exc:  # noqa: BLE001
        REPORT["douyin_ai"] = f"ERROR {exc!r}"

    # ---- 视频号：视频标注 ----
    try:
        from uploader.tencent_uploader.main import TencentBaseUploader

        label = os.environ.get("PUBLISH_TENCENT_LABEL", "含AI生成内容")

        def make_tencent(orig):
            async def apply_original_statement(self, page):
                if not ai:
                    wlog("AI_DECLARATION=skipped platform=tencent reason=ai_generated=false")
                    return
                self.content_label = label
                await orig(self, page)            # 上游失败只告警不抛错；成功时会输出「视频标注已选择」
            return apply_original_statement

        ok = _patch_method(TencentBaseUploader, "apply_original_statement", make_tencent)
        REPORT["tencent_ai"] = "patched" if ok else "MISSING apply_original_statement（上游已变更）"
    except Exception as exc:  # noqa: BLE001
        REPORT["tencent_ai"] = f"ERROR {exc!r}"

    # ---- 小红书：内容类型声明（上游写死「来源转载」）----
    try:
        from uploader.xiaohongshu_uploader.main import XiaoHongShuBaseUploader

        xhs_label = os.environ.get("PUBLISH_XHS_AI_LABEL", "笔记含AI合成内容")

        def make_xhs(orig):
            async def check_original_declaration(self, page):
                if not ai:
                    wlog("AI_DECLARATION=skipped platform=xiaohongshu reason=ai_generated=false"
                         "（同时已关闭上游写死的「来源转载」声明）")
                    return
                try:
                    trigger = page.get_by_text("添加内容类型声明", exact=False).first
                    try:
                        await trigger.scroll_into_view_if_needed(timeout=5000)
                    except Exception:  # noqa: BLE001
                        pass
                    await trigger.click(force=True)
                    await page.wait_for_timeout(1500)
                    option = page.get_by_text(xhs_label, exact=True).first
                    await option.wait_for(state="visible", timeout=8000)
                    await option.click(force=True)
                    await page.wait_for_timeout(800)
                    try:    # 部分版本选项后带「确认」按钮；没有则忽略
                        confirm = page.get_by_role("button", name="确认").first
                        if await confirm.count():
                            await confirm.click(timeout=3000)
                    except Exception:  # noqa: BLE001
                        pass
                    await page.wait_for_timeout(800)
                    # 注意：未在真机验证过页面文案，只能报告「已尝试」，须人工复核
                    wlog(f"AI_DECLARATION=attempted platform=xiaohongshu label={xhs_label}")
                except Exception as exc:  # noqa: BLE001
                    wlog(f"AI_DECLARATION=failed platform=xiaohongshu reason={exc!r}")
                    try:
                        await page.keyboard.press("Escape")
                    except Exception:  # noqa: BLE001
                        pass
            return check_original_declaration

        ok = _patch_method(XiaoHongShuBaseUploader, "check_original_declaration", make_xhs)
        REPORT["xiaohongshu_ai"] = "patched" if ok else "MISSING check_original_declaration（上游已变更）"
    except Exception as exc:  # noqa: BLE001
        REPORT["xiaohongshu_ai"] = f"ERROR {exc!r}"

    # 快手 / B站：上游无声明能力，不 patch（publish 侧会标记 manual_required）


# ------------------------------------------------------------------ 4. 国内平台直连
def patch_direct_network() -> None:
    """国内平台必须走国内直连：海外代理 IP 会导致上传失败，并触发账号异地风控。
    清除代理环境变量，并给 Chromium 注入 --no-proxy-server（忽略 Windows 系统代理）。
    设置 PUBLISH_DOMESTIC_DIRECT=0 可关闭。"""
    if os.environ.get("PUBLISH_DOMESTIC_DIRECT", "1") == "0":
        REPORT["direct_network"] = "skipped (PUBLISH_DOMESTIC_DIRECT=0)"
        return
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(key, None)
    os.environ["NO_PROXY"] = "*"
    patched = []
    for modname in ("patchright.async_api", "playwright.async_api"):
        try:
            mod = __import__(modname, fromlist=["BrowserType"])
        except ImportError:
            continue
        cls = mod.BrowserType
        for meth in ("launch", "launch_persistent_context"):
            orig = getattr(cls, meth, None)
            if orig is None or getattr(orig, "_direct_patched", False):
                continue

            def make(orig):
                async def wrapper(self, *args, **kwargs):
                    extra = list(kwargs.get("args") or [])
                    if "--no-proxy-server" not in extra:
                        extra.append("--no-proxy-server")
                    kwargs["args"] = extra
                    kwargs.pop("proxy", None)
                    # wechat 上游写死 channel="chrome"；优先改用独立 Patchright Chromium 避免被系统 Chrome 吞窗
                    if kwargs.get("channel") == "chrome" and not kwargs.get("executable_path"):
                        import glob
                        hits = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-*\chrome-win*\chrome.exe"))
                        if hits:
                            kwargs.pop("channel", None)
                            kwargs["executable_path"] = hits[0]
                    return await orig(self, *args, **kwargs)
                wrapper._direct_patched = True
                return wrapper

            setattr(cls, meth, make(orig))
            patched.append(f"{modname}.{meth}")
    REPORT["direct_network"] = "ok " + ",".join(patched) if patched else "no browser module found"


# ------------------------------------------------------------------ 5. CSP 绕过（修复抖音视频分片上传失败）
def patch_bypass_csp() -> None:
    """根因（2026-12 实测，见 publish/tools/douyin_upload_debug.py）：
    patchright 的 add_init_script（上游 set_init_script 注入 stealth.min.js）通过拦截文档并改写
    CSP 响应头实现，改写后 script-src 只含 nonce/'self'/*，不含 blob:，而抖音视频上传 SDK
    需要用 blob: Worker 做分片读取/上传 → 控制台报「Creating a worker from 'blob:...' violates CSP」，
    分片上传只做到 phase=init 就卡住，约 60 秒后页面显示「上传失败」。
    不注入 stealth 或 context 开 bypass_csp=True 都能正常上传；这里选后者以保留反检测脚本。
    设置 PUBLISH_BYPASS_CSP=0 可关闭。"""
    if os.environ.get("PUBLISH_BYPASS_CSP", "1") == "0":
        REPORT["bypass_csp"] = "skipped (PUBLISH_BYPASS_CSP=0)"
        return
    patched = []
    for modname in ("patchright.async_api", "playwright.async_api"):
        try:
            mod = __import__(modname, fromlist=["Browser", "BrowserType"])
        except ImportError:
            continue
        for cls, meth in ((mod.Browser, "new_context"), (mod.Browser, "new_page"),
                          (mod.BrowserType, "launch_persistent_context")):
            orig = getattr(cls, meth, None)
            if orig is None or getattr(orig, "_csp_patched", False):
                continue

            def make(orig):
                async def wrapper(self, *args, **kwargs):
                    kwargs.setdefault("bypass_csp", True)
                    return await orig(self, *args, **kwargs)
                wrapper._csp_patched = True
                return wrapper

            setattr(cls, meth, make(orig))
            patched.append(f"{modname}.{cls.__name__}.{meth}")
    REPORT["bypass_csp"] = "ok " + ",".join(patched) if patched else "no browser module found"


# ------------------------------------------------------------------ 6. 抖音上传失败重试上限
class UploadRetryExceeded(BaseException):
    """继承 BaseException：上游上传循环用 `except Exception` 吞掉一切异常，普通异常抛不出去。"""


def patch_douyin_upload_retry() -> None:
    """上游 upload() 里 `while True` 检测到「上传失败」就调 handle_upload_error 重传，没有上限，
    会无限循环卡死 publish。这里给 handle_upload_error 计数，超过上限抛 UploadRetryExceeded。"""
    try:
        max_retry = int(os.environ.get("PUBLISH_DOUYIN_MAX_UPLOAD_RETRY", "3"))
    except ValueError:
        max_retry = 3
    try:
        from uploader.douyin_uploader.main import DouYinVideo
    except Exception as exc:  # noqa: BLE001
        REPORT["douyin_upload_retry"] = f"ERROR {exc!r}"
        return

    def make(orig):
        async def handle_upload_error(self, page):
            count = getattr(self, "_publish_upload_retries", 0) + 1
            self._publish_upload_retries = count
            if count > max_retry:
                shot = RUNTIME / "debug" / "douyin_upload_failed.png"
                try:
                    shot.parent.mkdir(parents=True, exist_ok=True)
                    await page.screenshot(path=str(shot), full_page=True)
                except Exception:  # noqa: BLE001
                    shot = None
                raise UploadRetryExceeded(
                    f"抖音视频上传失败，已重试 {max_retry} 次仍失败，放弃" + (f"（截图: {shot}）" if shot else ""))
            wlog(f"DOUYIN_UPLOAD_RETRY={count}/{max_retry}")
            return await orig(self, page)
        return handle_upload_error

    ok = _patch_method(DouYinVideo, "handle_upload_error", make)
    REPORT["douyin_upload_retry"] = f"patched max={max_retry}" if ok else "MISSING handle_upload_error（上游已变更）"


# ------------------------------------------------------------------ 7. 抖音短信验证等待超时
def patch_douyin_sms_timeout() -> None:
    """上游发布循环遇到短信验证码弹窗会无限等待 verify_code.txt。这里包装模块级 _read_verify_code：
    从首次等待起超过 PUBLISH_DOUYIN_SMS_TIMEOUT 秒（默认 600）仍未拿到验证码就抛错退出（退出码 3）。
    只是不再死等，不会绕过验证。"""
    import time

    try:
        timeout = float(os.environ.get("PUBLISH_DOUYIN_SMS_TIMEOUT", "600"))
    except ValueError:
        timeout = 600.0
    try:
        import uploader.douyin_uploader.main as dmain
    except Exception as exc:  # noqa: BLE001
        REPORT["douyin_sms_timeout"] = f"ERROR {exc!r}"
        return
    orig = getattr(dmain, "_read_verify_code", None)
    if orig is None:
        REPORT["douyin_sms_timeout"] = "MISSING _read_verify_code（上游已变更）"
        return
    state = {"since": None}

    async def _read_verify_code(code_file: str) -> str:
        code = await orig(code_file)
        if code:
            state["since"] = None
            return code
        if state["since"] is None:
            state["since"] = time.monotonic()
            wlog(f"DOUYIN_SMS_REQUIRED 请把短信验证码写入 {code_file}（{int(timeout)} 秒内）")
        elif time.monotonic() - state["since"] > timeout:
            raise UploadRetryExceeded(f"抖音发布需要短信验证码，等待 {int(timeout)} 秒未收到（{code_file}），放弃")
        return code

    dmain._read_verify_code = _read_verify_code
    REPORT["douyin_sms_timeout"] = f"patched timeout={int(timeout)}s"


# ------------------------------------------------------------------ 8. 抖音同步发布到番茄小说/红果短剧
def patch_douyin_cross_publish() -> None:
    """抖音发布页开启「同时发布到」并勾选指定关联应用（默认：番茄小说,红果短剧）及「记住我的选择」。
    通过环境变量 PUBLISH_DOUYIN_SYNC_APPS 控制（逗号分隔，设为 0/false/off 关闭）。"""
    raw = os.environ.get("PUBLISH_DOUYIN_SYNC_APPS", "番茄小说,红果短剧").strip()
    if not raw or raw.lower() in ("0", "false", "off", "none"):
        REPORT["douyin_cross_publish"] = "skipped (disabled)"
        return
    apps = [x.strip() for x in raw.split(",") if x.strip()]
    try:
        from uploader.douyin_uploader.main import DouYinVideo
    except Exception as exc:  # noqa: BLE001
        REPORT["douyin_cross_publish"] = f"ERROR {exc!r}"
        return

    async def _ensure_switch_on(page, label_text: str) -> bool:
        """在包含 label_text 的选项行内查找 switch/checkbox，未开启则点击开启。"""
        js = """(labelText) => {
            const norm = s => (s || '').replace(/\\s+/g, '');
            const target = norm(labelText);
            const all = Array.from(document.querySelectorAll('*'));
            const leaf = all.find(el => {
                if (el.children.length > 2) return false;
                return norm(el.textContent) === target || norm(el.textContent).startsWith(target);
            });
            if (!leaf) return 'not_found';
            let box = leaf;
            for (let i = 0; i < 6 && box && box.parentElement; i++) {
                const sw = box.querySelector('[role="switch"], input[type="checkbox"], [class*="switch"]');
                if (sw) {
                    const checked = sw.getAttribute('aria-checked') === 'true'
                        || sw.checked === true
                        || /checked|active|on/i.test(sw.className || '');
                    if (checked) return 'already_on';
                    sw.click();
                    return 'clicked';
                }
                box = box.parentElement;
            }
            return 'no_switch';
        }"""
        try:
            res = await page.evaluate(js, label_text)
            wlog(f"DOUYIN_SYNC_APP label={label_text} result={res}")
            return res in ("already_on", "clicked")
        except Exception as exc:  # noqa: BLE001
            wlog(f"DOUYIN_SYNC_APP label={label_text} error={exc!r}")
            return False

    def make(orig):
        async def apply_self_declaration(self, page):
            await orig(self, page)
            try:
                radio = page.get_by_text("同时发布到", exact=False).first
                if await radio.count():
                    try:
                        await radio.scroll_into_view_if_needed(timeout=4000)
                    except Exception:  # noqa: BLE001
                        pass
                    await radio.click(force=True)
                    await page.wait_for_timeout(600)
                for app in apps:
                    await _ensure_switch_on(page, app)
                    await page.wait_for_timeout(300)
                await _ensure_switch_on(page, "记住我的选择")
                await page.wait_for_timeout(400)
            except Exception as exc:  # noqa: BLE001
                wlog(f"DOUYIN_SYNC_APP_ERROR {exc!r}")
        return apply_self_declaration

    ok = _patch_method(DouYinVideo, "apply_self_declaration", make)
    REPORT["douyin_cross_publish"] = f"patched apps={','.join(apps)}" if ok else "MISSING apply_self_declaration"


# ------------------------------------------------------------------ 入口
def main(argv: list[str]) -> int:
    if not VENDOR.is_dir():
        print(f"[publish-wrapper] vendor 目录不存在: {VENDOR}", file=sys.stderr)
        return 2
    install_conf_shim()
    sys.path.insert(0, str(VENDOR))
    os.chdir(RUNTIME)                                  # qrcode.png 等相对路径文件落在运行时目录
    patch_cookie_paths()
    patch_ai_declaration()
    patch_direct_network()
    patch_bypass_csp()
    patch_douyin_upload_retry()
    patch_douyin_sms_timeout()
    patch_douyin_cross_publish()
    for key, val in REPORT.items():
        wlog(f"patch {key}: {val}")
    if argv and argv[0] == "--selfcheck":
        import sau_cli  # noqa: F401  验证上游 CLI 可导入

        print(json.dumps({"report": REPORT, "platforms": sorted(sau_cli.PLATFORMS)}, ensure_ascii=False))
        return 0
    if argv and argv[0] == "--parse-only":
        # 只用上游真实的 argparse 解析参数（含「文件必须存在」「schedule 格式」等校验），不执行
        import sau_cli

        ns = sau_cli.build_parser().parse_args(argv[1:])
        print(f"PARSE_OK platform={ns.platform} action={ns.action}")
        return 0
    import sau_cli

    try:
        return int(sau_cli.main(argv) or 0)
    except UploadRetryExceeded as exc:
        wlog(f"UPLOAD_FAILED {exc}")
        print(str(exc), file=sys.stderr, flush=True)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
