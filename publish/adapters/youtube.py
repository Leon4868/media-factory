"""YouTube Data API v3 适配器：上传 Shorts（官方定时发布）。

要点：
  - OAuth 本地授权：`python -m publish auth youtube --account <alias>`，
    token 存 publish/cookies/youtube/token_<alias>.json（多账号各自一份）。
  - 定时发布：privacyStatus=private + publishAt(RFC3339 UTC) —— 官方定时。
  - 标题带 #Shorts、categoryId、selfDeclaredMadeForKids=false、
    containsSyntheticMedia=ai_generated、可选缩略图。
  - 配额 / token 过期会抛 QuotaError / AuthError，错误信息给出可执行的处理办法。

Google 相关库在函数内惰性导入：dry-run、plan、单测不需要装它们也不触网。
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any

from publish.adapters.base import Adapter, AuthError, PublishError, PublishResult, QuotaError
from publish.config import COOKIES_DIR
from publish.models import PublishContext, safe_name
from publish.timeutil import rfc3339_utc

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
YT_COOKIE_DIR = COOKIES_DIR / "youtube"
MAX_TITLE = 100
MAX_DESC_BYTES = 5000
MAX_TAGS_CHARS = 480           # 官方上限 500，留余量
RETRIABLE_STATUS = (500, 502, 503, 504)


# ---------------------------------------------------------------- 路径 / 文本工具
def token_path(account: str) -> Path:
    return YT_COOKIE_DIR / f"token_{safe_name(account)}.json"


def client_secret_path(account: str, cfg: dict) -> Path | None:
    """查找 OAuth 客户端文件：配置显式指定 > client_secret_<alias>.json > client_secret.json。"""
    explicit = (cfg.get("youtube") or {}).get("client_secret")
    candidates = [Path(explicit)] if explicit else []
    candidates += [
        YT_COOKIE_DIR / f"client_secret_{safe_name(account)}.json",
        YT_COOKIE_DIR / "client_secret.json",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def ensure_shorts_title(title: str, suffix: str = "#Shorts") -> str:
    """标题带 #Shorts（已有则不重复），总长不超过 100 字符。"""
    title = title.strip()
    if suffix.lower() in title.lower():
        return title[:MAX_TITLE]
    room = MAX_TITLE - len(suffix) - 1
    if len(title) > room:
        title = title[: room - 1].rstrip() + "…"
    return f"{title} {suffix}"


def build_description(desc: str, tags: list[str], suffix: str = "#Shorts") -> str:
    """描述末尾补 #Shorts 与最多 3 个 hashtag；超长按字节截断。"""
    parts = [desc.strip()] if desc.strip() else []
    hashtags = [f"#{t.replace(' ', '')}" for t in tags[:3]]
    if suffix.lower() not in desc.lower():
        hashtags.append(suffix)
    if hashtags:
        parts.append(" ".join(hashtags))
    text = "\n\n".join(parts)
    raw = text.encode("utf-8")
    if len(raw) > MAX_DESC_BYTES:
        text = raw[:MAX_DESC_BYTES].decode("utf-8", errors="ignore")
    return text


def clean_tags(tags: list[str]) -> list[str]:
    """YouTube tags：每个 ≤100 字符，总长（含引号逗号）≤500，留余量。"""
    out: list[str] = []
    total = 0
    for t in tags:
        t = t.strip().lstrip("#")[:100]
        if not t:
            continue
        cost = len(t) + (2 if " " in t else 0) + 1
        if total + cost > MAX_TAGS_CHARS:
            break
        out.append(t)
        total += cost
    return out


def build_body(ctx: PublishContext, cfg: dict, include_synthetic: bool = True) -> dict[str, Any]:
    """构造 videos.insert 的 body（纯函数，便于单测）。"""
    yt = cfg.get("youtube") or {}
    suffix = yt.get("shorts_suffix", "#Shorts")
    snippet: dict[str, Any] = {
        "title": ensure_shorts_title(ctx.title, suffix),
        "description": build_description(ctx.desc, ctx.tags, suffix),
        "tags": clean_tags(ctx.tags),
        "categoryId": str(yt.get("category_id", "24")),
    }
    if ctx.lang:
        snippet["defaultLanguage"] = ctx.lang
        snippet["defaultAudioLanguage"] = ctx.lang
    status: dict[str, Any] = {
        "selfDeclaredMadeForKids": False,
        "embeddable": True,
        "license": "youtube",
    }
    if ctx.publish_at is not None:
        # 官方定时发布：必须 private + publishAt
        status["privacyStatus"] = "private"
        status["publishAt"] = rfc3339_utc(ctx.publish_at)
    else:
        status["privacyStatus"] = yt.get("immediate_privacy", "private")
    if include_synthetic:
        status["containsSyntheticMedia"] = bool(ctx.ai_generated)
    return {"snippet": snippet, "status": status}


# ---------------------------------------------------------------- 授权
def _load_google():
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise PublishError(
            "缺少 Google 依赖，请执行: pip install -r publish/requirements.txt"
        ) from exc
    return Credentials, Request, RefreshError


def authorize(account: str, cfg: dict, open_browser: bool = True) -> Path:
    """交互式 OAuth（本地回环授权），把 token 存到 cookies/youtube/token_<alias>.json。"""
    secret = client_secret_path(account, cfg)
    if secret is None:
        raise AuthError(
            "找不到 OAuth 客户端文件 client_secret.json。请在 Google Cloud Console 创建"
            "「桌面应用」类型的 OAuth 客户端并下载 JSON，放到:\n"
            f"  {YT_COOKIE_DIR / 'client_secret.json'}\n"
            f"（或 client_secret_{safe_name(account)}.json 作为该账号专用）。详见 publish/README.md。"
        )
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:  # pragma: no cover
        raise PublishError("缺少 google-auth-oauthlib，请 pip install -r publish/requirements.txt") from exc
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    creds = _robust_local_auth(flow, open_browser=open_browser)
    path = token_path(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(creds.to_json(), encoding="utf-8")
    return path


def _robust_local_auth(flow, open_browser: bool = True, timeout_sec: int = 600):
    """本地回环授权：只接受带正确 state + code 的回调，忽略预加载/旧标签页等干扰请求。"""
    import http.server
    import socket
    import time
    import webbrowser
    from urllib.parse import parse_qs, urlparse

    with socket.socket() as s:                       # 取一个空闲端口
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    flow.redirect_uri = f"http://localhost:{port}/"
    # offline + consent：确保返回 refresh_token，后续无需再次打开浏览器
    auth_url, state = flow.authorization_url(access_type="offline", prompt="consent")
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):                # 静默
            pass

        def do_GET(self):
            qs = parse_qs(urlparse(self.path).query)
            got_state = (qs.get("state") or [""])[0]
            if "error" in qs and got_state == state:
                result["error"] = qs["error"][0]
                msg = "授权被拒绝或失败，请回到终端查看。"
            elif "code" in qs and got_state == state:
                result["code"] = qs["code"][0]
                msg = "授权成功，可以关闭此页面并回到终端。"
            else:                                    # 干扰请求：忽略，继续等待
                msg = "等待 Google 授权回调中……（这是无关请求，已忽略）"
            body = msg.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    server.timeout = 1
    print(f"请在浏览器完成 Google 授权：{auth_url}", flush=True)
    if open_browser:
        webbrowser.open(auth_url, new=1)
    deadline = time.time() + timeout_sec
    try:
        while not result and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if "error" in result:
        raise AuthError(f"Google 授权失败: {result['error']}")
    if "code" not in result:
        raise AuthError(f"等待授权超时（{timeout_sec}s），请重新运行 auth")
    flow.fetch_token(code=result["code"])
    return flow.credentials


def load_credentials(account: str):
    """读取并按需刷新 token；失败抛 AuthError（附修复命令）。"""
    Credentials, Request, RefreshError = _load_google()
    path = token_path(account)
    fix = f"python -m publish auth youtube --account {account}"
    if not path.is_file():
        raise AuthError(f"YouTube 账号 {account!r} 尚未授权（缺少 {path.name}）。请先运行: {fix}")
    try:
        creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    except (ValueError, json.JSONDecodeError) as exc:
        raise AuthError(f"token 文件损坏（{path}）: {exc}。请重新运行: {fix}") from exc
    if creds.valid:
        return creds
    if creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise AuthError(
                f"YouTube token 已失效或被撤销（{exc}）。"
                "若 OAuth 同意屏幕处于「测试」状态，refresh token 7 天后会过期。"
                f"请重新授权: {fix}"
            ) from exc
        path.write_text(creds.to_json(), encoding="utf-8")
        return creds
    raise AuthError(f"token 已过期且没有 refresh_token，请重新授权: {fix}")


class _RequestsHttp:
    """用 requests.Session 实现 googleapiclient 所需的 httplib2.Http 最小接口，
    彻底规避 httplib2 在 Windows 代理环境下无超时挂死的问题。"""

    def __init__(self, creds, timeout: int = 120):
        import httplib2
        import requests
        from google.auth.transport.requests import Request

        self._creds = creds
        self._timeout = timeout
        self._session = requests.Session()
        self._httplib2_response = httplib2.Response
        self._Request = Request

    def request(self, uri, method="GET", body=None, headers=None,
                redirections=5, connection_type=None):
        if self._creds.expired and self._creds.refresh_token:
            self._creds.refresh(self._Request())
        hdrs = dict(headers or {})
        self._creds.apply(hdrs)
        if body is None:
            data = None
        elif isinstance(body, (bytes, bytearray)):
            data = body
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = body
        resp = self._session.request(
            method=method,
            url=uri,
            data=data,
            headers=hdrs,
            timeout=self._timeout,
            allow_redirects=False,
        )
        h2_headers = {k.lower(): v for k, v in resp.headers.items()}
        h2_headers["status"] = str(resp.status_code)
        return self._httplib2_response(h2_headers), resp.content


def _make_requests_http(creds, timeout: int = 120):
    return _RequestsHttp(creds, timeout=timeout)


# ---------------------------------------------------------------- 错误翻译
def _http_error_info(exc) -> tuple[int, str, str]:
    """从 HttpError 提取 (http状态码, reason, message)。"""
    status = getattr(getattr(exc, "resp", None), "status", 0) or 0
    reason, message = "", str(exc)
    try:
        payload = json.loads(exc.content.decode("utf-8"))
        err = payload.get("error", {})
        message = err.get("message", message)
        errors = err.get("errors") or []
        if errors:
            reason = errors[0].get("reason", "")
    except Exception:  # noqa: BLE001 - 解析失败就用原始信息
        pass
    return int(status), reason, message


def translate_http_error(exc) -> PublishError:
    """把 googleapiclient.errors.HttpError 翻译成语义明确的 PublishError。"""
    status, reason, message = _http_error_info(exc)
    if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"):
        return QuotaError(
            f"YouTube API 配额超限（{reason}）。默认每日 10,000 单位，一次 videos.insert 约 1600 单位"
            "（约 6 个视频/天），太平洋时间 0 点重置；可在 Cloud Console 申请提高配额，"
            "或把 plan 的 --per-day 调小后明天再跑。"
        )
    if reason == "uploadLimitExceeded":
        return QuotaError("该 YouTube 频道已达到每日上传数量上限（uploadLimitExceeded），请稍后再试。")
    if status == 401 or reason in ("authError", "invalidCredentials"):
        return AuthError(f"YouTube 认证失败（{reason or status}）：{message}。请重新运行 auth 命令授权。")
    if reason in ("youtubeSignupRequired",):
        return PublishError("该 Google 账号尚未创建 YouTube 频道（youtubeSignupRequired），请先在网页创建频道。")
    if status == 403:
        return PublishError(
            f"YouTube 拒绝请求（403 {reason}）：{message}。常见原因：API 未启用、账号不是频道所有者、"
            "或该 API 项目未通过审核导致上传被锁为私享。"
        )
    return PublishError(f"YouTube API 错误 HTTP {status} {reason}: {message}")


# ---------------------------------------------------------------- 适配器
class YouTubeAdapter(Adapter):
    platform = "youtube"

    def check(self, ctx: PublishContext) -> tuple[list[str], list[str]]:
        warns: list[str] = []
        if not token_path(ctx.account).is_file():
            if client_secret_path(ctx.account, self.cfg) is None:
                warns.append(
                    f"账号 {ctx.account!r} 未授权，且找不到 client_secret.json "
                    f"（放到 {YT_COOKIE_DIR / 'client_secret.json'}，然后 auth youtube）"
                )
            else:
                warns.append(f"账号 {ctx.account!r} 尚未授权，请先: python -m publish auth youtube --account {ctx.account}")
        if ctx.cover is None and ctx.job.meta.get("cover_path"):
            warns.append("cover_path 指向的文件不存在，将跳过缩略图")
        return [], warns

    def describe(self, ctx: PublishContext) -> list[str]:
        body = build_body(ctx, self.cfg)
        lines = [
            f"[youtube] 以账号 {ctx.account!r} 上传 Shorts: {ctx.video.name}",
            f"  title      : {body['snippet']['title']}",
            f"  categoryId : {body['snippet']['categoryId']}  tags: {body['snippet']['tags']}",
            f"  privacy    : {body['status']['privacyStatus']}"
            + (f"  publishAt(UTC): {body['status']['publishAt']}" if "publishAt" in body["status"] else "  (立即，无 publishAt)"),
            f"  madeForKids: False  containsSyntheticMedia: {body['status'].get('containsSyntheticMedia')}",
        ]
        if (self.cfg.get("youtube") or {}).get("set_thumbnail", True):
            lines.append(f"  thumbnail  : {ctx.cover if ctx.cover else '（无封面，跳过）'}")
        return lines

    # ------------------------------------------------------------ 上传
    def publish(self, ctx: PublishContext) -> PublishResult:
        creds = load_credentials(ctx.account)
        try:
            from googleapiclient.discovery import build
            from googleapiclient.errors import HttpError
            from googleapiclient.http import MediaFileUpload
        except ImportError as exc:  # pragma: no cover
            raise PublishError("缺少 google-api-python-client，请 pip install -r publish/requirements.txt") from exc

        yt_cfg = self.cfg.get("youtube") or {}
        service = build("youtube", "v3", http=_make_requests_http(creds), cache_discovery=False)
        chunk = int(float(yt_cfg.get("chunk_mb", 8)) * 1024 * 1024)
        media = MediaFileUpload(str(ctx.video), chunksize=chunk, resumable=True, mimetype="video/*")
        include_synth = True
        response = None
        for attempt in range(2):          # 第 2 次仅用于「API 不认 containsSyntheticMedia」时降级
            body = build_body(ctx, self.cfg, include_synthetic=include_synth)
            request = service.videos().insert(part="snippet,status", body=body, media_body=media)
            try:
                response = self._run_upload(request, HttpError, int(yt_cfg.get("max_retries", 5)))
                break
            except HttpError as exc:
                _, reason, message = _http_error_info(exc)
                if include_synth and "containsSyntheticMedia" in message:
                    include_synth = False
                    ctx.warnings.append("API 不接受 containsSyntheticMedia，已降级为不带该标志重试")
                    media = MediaFileUpload(str(ctx.video), chunksize=chunk, resumable=True, mimetype="video/*")
                    continue
                raise translate_http_error(exc) from exc
        if not response or "id" not in response:
            raise PublishError(f"YouTube 返回异常，没有 video id: {response!r}")
        video_id = response["id"]

        extra: dict[str, Any] = {"privacyStatus": body["status"]["privacyStatus"]}
        if "publishAt" in body["status"]:
            extra["publishAt"] = body["status"]["publishAt"]
        if ctx.cover and yt_cfg.get("set_thumbnail", True):
            try:
                service.thumbnails().set(
                    videoId=video_id, media_body=MediaFileUpload(str(ctx.cover))
                ).execute()
                extra["thumbnail"] = "set"
            except HttpError as exc:   # 缩略图失败不影响视频本身
                _, reason, message = _http_error_info(exc)
                extra["thumbnail"] = f"failed:{reason or 'error'}"
                ctx.warnings.append(f"缩略图设置失败（{reason}）：{message}（自定义缩略图需频道已通过手机验证）")
        return PublishResult(
            video_id=video_id,
            url=f"https://www.youtube.com/shorts/{video_id}",
            ai_declaration="confirmed" if include_synth and ctx.ai_generated else
            ("not_needed" if not ctx.ai_generated else "unconfirmed"),
            extra=extra,
        )

    @staticmethod
    def _run_upload(request, HttpError, max_retries: int) -> dict:
        """断点续传循环：对 5xx / 网络抖动做指数退避重试。"""
        response = None
        retries = 0
        while response is None:
            try:
                _, response = request.next_chunk()
                retries = 0
            except HttpError as exc:
                status, _, _ = _http_error_info(exc)
                if status in RETRIABLE_STATUS and retries < max_retries:
                    retries += 1
                    time.sleep(min(60, 2 ** retries + random.random()))
                    continue
                raise
            except (ConnectionError, TimeoutError, OSError) as exc:
                if retries < max_retries:
                    retries += 1
                    time.sleep(min(60, 2 ** retries + random.random()))
                    continue
                raise PublishError(f"网络中断且重试 {max_retries} 次仍失败: {exc}") from exc
        return response
