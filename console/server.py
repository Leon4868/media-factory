"""aiohttp 本地 Web 控制台后端服务、本地 CSRF 防护与 HTTP 206 流媒体实现。"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from console.config import ConsoleConfig, load_console_config
from console.services import ConsoleService
from console.task_runner import (
    PublishConfirmError,
    TaskConflictError,
    TaskNotFoundError,
    TaskRunner,
    normalize_publish_filters,
)
from console.validators import (
    PathSecurityError,
    ValidationError,
    is_sensitive_path,
    safe_resolve_under,
)

ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
ALLOWED_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
MEDIA_CHUNK_SIZE = 64 * 1024  # 64 KB

_MIME_MAP: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".ass": "text/plain; charset=utf-8",
    ".ps1": "text/plain; charset=utf-8",
    ".jsonl": "text/plain; charset=utf-8",
}

_RANGE_FULL_RE = re.compile(r"^bytes=(\d+)-(\d+)\Z", re.IGNORECASE)
_RANGE_START_RE = re.compile(r"^bytes=(\d+)-\Z", re.IGNORECASE)
_RANGE_SUFFIX_RE = re.compile(r"^bytes=-(\d+)\Z", re.IGNORECASE)


class InvalidJsonError(Exception):
    """请求体 JSON 语法错误，映射 HTTP 400。"""


def _json_error(
    status: int,
    error: str,
    code: str,
    details: list[str] | None = None,
) -> web.Response:
    body = {
        "error": error,
        "code": code,
        "details": list(details or []),
    }
    return web.json_response(body, status=status)


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_MAP:
        return _MIME_MAP[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed:
        if guessed.startswith("text/") or guessed in ("application/json", "application/javascript"):
            return f"{guessed}; charset=utf-8"
        return guessed
    return "application/octet-stream"


def _extract_host_without_port(raw_host: str) -> str:
    h = raw_host.strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        if end == -1:
            return ""
        rest = h[end + 1 :]
        if rest and not rest.startswith(":"):
            return ""
        return h[: end + 1]
    if h.count(":") == 1:
        return h.split(":", 1)[0]
    return h


def _is_loopback_origin_url(raw_url: str) -> bool:
    try:
        parsed = urlsplit(raw_url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "http":
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in ALLOWED_LOOPBACK_HOSTNAMES


def _parse_byte_range(range_header: str, total: int) -> tuple[int, int] | None:
    """解析单字节 Range 头；非法、多范围或越界时返回 None。"""
    spec = range_header.strip()
    if not spec or "," in spec or total <= 0:
        return None

    m_full = _RANGE_FULL_RE.match(spec)
    if m_full:
        start = int(m_full.group(1))
        end = int(m_full.group(2))
        if start > end or start >= total:
            return None
        return start, min(end, total - 1)

    m_start = _RANGE_START_RE.match(spec)
    if m_start:
        start = int(m_start.group(1))
        if start >= total:
            return None
        return start, total - 1

    m_suffix = _RANGE_SUFFIX_RE.match(spec)
    if m_suffix:
        suffix = int(m_suffix.group(1))
        if suffix <= 0:
            return None
        start = max(0, total - suffix)
        return start, total - 1

    return None


async def _read_json_dict(request: web.Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw_bytes = await request.read()
    if not raw_bytes.strip():
        if allow_empty:
            return {}
        raise InvalidJsonError("请求体不能为空，需要合法的 JSON 对象")
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidJsonError(f"请求体 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("请求体顶层必须为 JSON 对象 (dict)")
    return data


def _parse_query_int(request: web.Request, key: str, default: int, *, min_val: int = 0) -> int:
    raw = request.query.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise ValidationError(f"查询参数 {key} 必须为整数: {raw!r}") from exc
    if val < min_val:
        raise ValidationError(f"查询参数 {key} 不能小于 {min_val}: {val}")
    return val


@web.middleware
async def security_csrf_middleware(
    request: web.Request,
    handler: web.Handler,
) -> web.StreamResponse:
    """本地 CSRF 与 DNS Rebinding 防护中间件（SPEC 7.1）。"""
    host_val = _extract_host_without_port(request.headers.get("Host", ""))
    if host_val not in ALLOWED_HOSTS:
        return _json_error(
            403,
            "禁止非本地回环 Host 访问控制台（DNS Rebinding 防护）",
            "FORBIDDEN_HOST",
        )

    origin = request.headers.get("Origin")
    if origin is not None and not _is_loopback_origin_url(origin):
        return _json_error(
            403,
            "禁止非本机 HTTP Origin 来源的请求",
            "FORBIDDEN_ORIGIN",
        )

    referer = request.headers.get("Referer")
    if referer is not None and not _is_loopback_origin_url(referer):
        return _json_error(
            403,
            "禁止非本机 HTTP Referer 来源的请求",
            "FORBIDDEN_REFERER",
        )

    if request.method in WRITE_METHODS:
        ctype = request.headers.get("Content-Type", "").lower()
        if "application/json" not in ctype:
            return _json_error(
                415,
                "写操作请求必须使用 Content-Type: application/json",
                "UNSUPPORTED_MEDIA_TYPE",
            )

    response = await handler(request)
    # 绝不添加 Access-Control-Allow-Origin: *
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


@web.middleware
async def error_middleware(
    request: web.Request,
    handler: web.Handler,
) -> web.StreamResponse:
    """统一异常映射与简体中文 JSON 错误输出。"""
    try:
        return await handler(request)
    except PathSecurityError as exc:
        return _json_error(403, str(exc), "PATH_FORBIDDEN")
    except PublishConfirmError as exc:
        return _json_error(403, str(exc), exc.code)
    except ValidationError as exc:
        return _json_error(422, str(exc), "VALIDATION_ERROR", exc.details)
    except InvalidJsonError as exc:
        return _json_error(400, str(exc), "INVALID_JSON")
    except TaskConflictError as exc:
        return _json_error(409, str(exc), "CONFLICT")
    except (TaskNotFoundError, FileNotFoundError, KeyError) as exc:
        return _json_error(404, str(exc), "NOT_FOUND")
    except web.HTTPException as exc:
        if exc.status == 404:
            return _json_error(404, "请求的接口或资源不存在", "NOT_FOUND")
        if exc.status == 405:
            return _json_error(405, "不支持的 HTTP 请求方法", "METHOD_NOT_ALLOWED")
        return _json_error(exc.status, exc.reason or "HTTP 请求错误", f"HTTP_{exc.status}")
    except Exception as exc:  # noqa: BLE001
        return _json_error(500, f"服务端内部异常: {exc}", "INTERNAL_ERROR")


async def _stream_file_response(
    request: web.Request,
    file_path: Path,
    *,
    allow_range: bool,
) -> web.StreamResponse:
    stat_res = await asyncio.to_thread(file_path.stat)
    total = stat_res.st_size
    mime = _guess_mime(file_path)

    range_header = request.headers.get("Range") if allow_range else None
    if not allow_range or range_header is None:
        if total == 0:
            headers = {"Content-Type": mime, "Content-Length": "0"}
            if allow_range:
                headers["Accept-Ranges"] = "bytes"
            return web.Response(status=200, body=b"", headers=headers)

        headers = {"Content-Type": mime, "Content-Length": str(total)}
        if allow_range:
            headers["Accept-Ranges"] = "bytes"
        resp = web.StreamResponse(status=200, headers=headers)
        await resp.prepare(request)
        fh = await asyncio.to_thread(file_path.open, "rb")
        try:
            while True:
                chunk = await asyncio.to_thread(fh.read, MEDIA_CHUNK_SIZE)
                if not chunk:
                    break
                await resp.write(chunk)
            await resp.write_eof()
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            await asyncio.to_thread(fh.close)
        return resp

    # 携带 Range 请求头
    if total == 0:
        return web.Response(
            status=416,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": "bytes */0",
            },
        )

    parsed_range = _parse_byte_range(range_header, total)
    if parsed_range is None:
        return web.Response(
            status=416,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{total}",
            },
        )

    start, end = parsed_range
    length = end - start + 1
    resp = web.StreamResponse(
        status=206,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Type": mime,
            "Content-Range": f"bytes {start}-{end}/{total}",
            "Content-Length": str(length),
        },
    )
    await resp.prepare(request)
    fh = await asyncio.to_thread(file_path.open, "rb")
    try:
        await asyncio.to_thread(fh.seek, start)
        remaining = length
        while remaining > 0:
            to_read = min(MEDIA_CHUNK_SIZE, remaining)
            chunk = await asyncio.to_thread(fh.read, to_read)
            if not chunk:
                break
            await resp.write(chunk)
            remaining -= len(chunk)
        await resp.write_eof()
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        await asyncio.to_thread(fh.close)
    return resp


def create_app(cfg: ConsoleConfig | None = None) -> web.Application:
    """创建并装配完整的 Media Factory 本地控制台 aiohttp 应用。"""
    resolved_cfg = cfg or load_console_config()
    service = ConsoleService(resolved_cfg)
    task_runner = TaskRunner(resolved_cfg)

    app = web.Application(
        middlewares=[security_csrf_middleware, error_middleware],
        client_max_size=16 * 1024 * 1024,
    )
    app["config"] = resolved_cfg
    app["service"] = service
    app["task_runner"] = task_runner

    async def on_startup(_app: web.Application) -> None:
        resolved_cfg.ensure_runtime_env()
        resolved_cfg.logs_dir.mkdir(parents=True, exist_ok=True)

    async def on_shutdown(_app: web.Application) -> None:
        await task_runner.shutdown()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)

    # ------------------------------------------------------------------
    # 7.2 静态页与媒体流接口
    # ------------------------------------------------------------------
    async def handle_index(request: web.Request) -> web.StreamResponse:
        index_path = resolved_cfg.static_dir / "index.html"
        if not index_path.is_file():
            raise FileNotFoundError("控制台前端首页 index.html 尚未就绪")
        return await _stream_file_response(request, index_path, allow_range=False)

    async def handle_static(request: web.Request) -> web.StreamResponse:
        rel_path = request.match_info.get("path", "")
        if is_sensitive_path(rel_path):
            raise PathSecurityError(f"禁止访问敏感路径: {rel_path!r}")
        resolved = safe_resolve_under(resolved_cfg.static_dir, rel_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"静态资源不存在: {rel_path}")
        return await _stream_file_response(request, resolved, allow_range=False)

    async def handle_media(request: web.Request) -> web.StreamResponse:
        root = request.match_info.get("root", "")
        rel_path = request.match_info.get("rel_path", "")
        if root == "workspace":
            base_dir = resolved_cfg.workspace_dir
        elif root == "assets":
            base_dir = resolved_cfg.assets_dir
        else:
            raise PathSecurityError(f"媒体根目录仅允许 workspace 或 assets，禁止: {root!r}")

        if is_sensitive_path(rel_path):
            raise PathSecurityError(f"禁止访问敏感文件或凭据路径: {rel_path!r}")

        resolved = safe_resolve_under(base_dir, rel_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"媒体文件不存在: {root}/{rel_path}")

        return await _stream_file_response(request, resolved, allow_range=True)

    # ------------------------------------------------------------------
    # 7.3 总览与品牌接口
    # ------------------------------------------------------------------
    async def handle_health(_request: web.Request) -> web.Response:
        data = await asyncio.to_thread(service.get_health)
        return web.json_response(data)

    async def handle_overview(_request: web.Request) -> web.Response:
        recent_tasks = task_runner.list_tasks(limit=5)
        data = await asyncio.to_thread(service.get_overview, recent_tasks)
        return web.json_response(data)

    async def handle_brand(_request: web.Request) -> web.Response:
        data = await asyncio.to_thread(service.get_brand_assets)
        return web.json_response(data)

    # ------------------------------------------------------------------
    # 7.4 爆款雷达（radar）接口
    # ------------------------------------------------------------------
    async def handle_get_radar(request: web.Request) -> web.Response:
        q = request.query
        data = await asyncio.to_thread(
            service.get_radar_data,
            source=q.get("source"),
            route=q.get("route"),
            selected=q.get("selected"),
            q=q.get("q"),
        )
        return web.json_response(data)

    async def handle_patch_candidates(request: web.Request) -> web.Response:
        payload = await _read_json_dict(request)
        res = await asyncio.to_thread(service.patch_candidates, payload.get("updates"))
        return web.json_response(res)

    async def handle_put_candidates(request: web.Request) -> web.Response:
        payload = await _read_json_dict(request)
        res = await asyncio.to_thread(service.put_candidates, payload.get("items"))
        return web.json_response(res)

    async def handle_put_inbox(request: web.Request) -> web.Response:
        payload = await _read_json_dict(request)
        res = await asyncio.to_thread(service.put_inbox, payload.get("content"))
        return web.json_response(res)

    # ------------------------------------------------------------------
    # 7.5 轨道 A（trackA）接口
    # ------------------------------------------------------------------
    async def handle_list_tracka(_request: web.Request) -> web.Response:
        data = await asyncio.to_thread(service.list_tracka_batches)
        return web.json_response(data)

    async def handle_get_tracka_batch(request: web.Request) -> web.Response:
        batch = request.match_info["batch"]
        data = await asyncio.to_thread(service.get_tracka_batch, batch)
        return web.json_response(data)

    # ------------------------------------------------------------------
    # 7.6 规则怪谈小说与 AI 漫剧（novel）接口
    # ------------------------------------------------------------------
    async def handle_list_novel_series(_request: web.Request) -> web.Response:
        data = await asyncio.to_thread(service.list_novel_series)
        return web.json_response(data)

    async def handle_get_novel_series(request: web.Request) -> web.Response:
        series_id = request.match_info["series_id"]
        data = await asyncio.to_thread(service.get_novel_series, series_id)
        return web.json_response(data)

    # ------------------------------------------------------------------
    # 7.7 成片渲染（render）接口
    # ------------------------------------------------------------------
    async def handle_get_render_jobs(_request: web.Request) -> web.Response:
        data = await asyncio.to_thread(service.get_render_jobs)
        return web.json_response(data)

    async def handle_put_ready_meta(request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        payload = await _read_json_dict(request)
        res = await asyncio.to_thread(service.update_ready_meta, job_id, payload.get("meta"))
        return web.json_response(res)

    # ------------------------------------------------------------------
    # 7.8 多平台发布（publish）接口
    # ------------------------------------------------------------------
    async def handle_get_publish_state(request: web.Request) -> web.Response:
        limit = _parse_query_int(request, "limit", 100, min_val=0)
        q = request.query
        data = await asyncio.to_thread(
            service.get_publish_state,
            limit=limit,
            status=q.get("status"),
            platform=q.get("platform"),
            job_id=q.get("job_id"),
        )
        return web.json_response(data)

    async def handle_post_publish_confirm_token(request: web.Request) -> web.Response:
        payload = await _read_json_dict(request, allow_empty=True)
        canonical = normalize_publish_filters(payload)
        summary = await asyncio.to_thread(service.preview_publish_targets, canonical)
        token_resp = await task_runner.create_publish_confirm_token(canonical, summary)
        return web.json_response(token_resp)

    # ------------------------------------------------------------------
    # 7.9 CLI 任务调度接口
    # ------------------------------------------------------------------
    async def handle_list_tasks(_request: web.Request) -> web.Response:
        return web.json_response({"tasks": task_runner.list_tasks()})

    async def handle_run_task(request: web.Request) -> web.Response:
        payload = await _read_json_dict(request)
        record = await task_runner.submit_task(payload.get("action"), payload.get("params"))
        return web.json_response({"task": record.to_summary_dict()}, status=202)

    async def handle_get_task(request: web.Request) -> web.Response:
        task_id = request.match_info["task_id"]
        after_line = _parse_query_int(request, "after_line", 0, min_val=0)
        data = task_runner.get_task_detail(task_id, after_line=after_line)
        return web.json_response(data)

    async def handle_cancel_task(request: web.Request) -> web.Response:
        task_id = request.match_info["task_id"]
        await _read_json_dict(request, allow_empty=True)
        record = await task_runner.cancel_task(task_id)
        return web.json_response({"ok": True, "task": record.to_summary_dict()})

    # 路由注册
    app.router.add_get("/", handle_index)
    app.router.add_get("/static/{path:.*}", handle_static)
    app.router.add_get("/api/media/{root}/{rel_path:.*}", handle_media)

    app.router.add_get("/api/health", handle_health)
    app.router.add_get("/api/overview", handle_overview)
    app.router.add_get("/api/brand", handle_brand)

    app.router.add_get("/api/radar", handle_get_radar)
    app.router.add_patch("/api/radar/candidates", handle_patch_candidates)
    app.router.add_put("/api/radar/candidates", handle_put_candidates)
    app.router.add_put("/api/radar/inbox", handle_put_inbox)

    app.router.add_get("/api/trackA", handle_list_tracka)
    app.router.add_get("/api/trackA/batches/{batch}", handle_get_tracka_batch)

    app.router.add_get("/api/novel/series", handle_list_novel_series)
    app.router.add_get("/api/novel/series/{series_id}", handle_get_novel_series)

    app.router.add_get("/api/render/jobs", handle_get_render_jobs)
    app.router.add_put("/api/render/ready/{job_id}/meta", handle_put_ready_meta)

    app.router.add_get("/api/publish/state", handle_get_publish_state)
    app.router.add_post("/api/publish/confirm-token", handle_post_publish_confirm_token)

    app.router.add_get("/api/tasks", handle_list_tasks)
    app.router.add_post("/api/tasks/run", handle_run_task)
    app.router.add_get("/api/tasks/{task_id}", handle_get_task)
    app.router.add_post("/api/tasks/{task_id}/cancel", handle_cancel_task)

    return app
