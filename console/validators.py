"""数据契约校验、路径白名单沙箱、敏感文件拦截与原子写入工具。"""
from __future__ import annotations

import math
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

# 允许的枚举常量（严格对齐 docs/CONTRACT.md 与 publish/models.py）
CANDIDATE_SOURCES = frozenset({"reddit", "youtube", "bilibili", "manual"})
CANDIDATE_ROUTES = frozenset({"overseas_to_cn", "cn_to_overseas", "track_a_inspiration"})
META_TRACKS = frozenset({"A", "E"})
META_ROUTES = frozenset({"overseas_to_cn", "cn_to_overseas", "ai_original"})
META_PLATFORMS = frozenset({"youtube", "douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent", "x"})
META_LANGS = frozenset({"en", "zh"})
EXPECTED_PLATFORM_LANG = {
    "youtube": "en",
    "x": "en",
    "douyin": "zh",
    "xiaohongshu": "zh",
    "bilibili": "zh",
    "kuaishou": "zh",
    "tencent": "zh",
}
VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".webm", ".mkv"})
COVER_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})

REQUIRED_META_FIELDS = (
    "job_id",
    "track",
    "route",
    "video_path",
    "cover_path",
    "title_en",
    "title_zh",
    "desc_en",
    "desc_zh",
    "tags_en",
    "tags_zh",
    "ai_generated",
    "source_url",
    "targets",
)

MAX_INBOX_BYTES = 512 * 1024  # 512 KB

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}\Z")
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_SENSITIVE_EXTS = (".yaml", ".yml", ".cookie", ".cookies", ".key", ".pem", ".p12", ".pfx", ".env")
_SENSITIVE_DIRS = frozenset({"cookies", "_logs", "secrets", ".git", ".venv", ".venv_sau"})


class PathSecurityError(Exception):
    """路径越界、路径穿越或尝试访问敏感凭据时抛出的安全异常。"""


class ValidationError(Exception):
    """业务数据或契约字段校验失败异常。"""

    def __init__(self, message: str, details: list[str] | None = None) -> None:
        super().__init__(message)
        self.details: list[str] = list(details or [])


def _is_int_strict(value: Any) -> bool:
    """严格判断是否为整数（显式排除 bool，因为 Python 中 bool 是 int 子类）。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    """严格判断是否为有限数值（排除 bool、NaN 与 Inf）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_valid_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return value.startswith("http://") or value.startswith("https://")


def _is_valid_iso8601(value: str) -> bool:
    try:
        datetime.fromisoformat(value)
        return True
    except ValueError:
        return False


def strip_ansi(text: str) -> str:
    """移除字符串中的 ANSI 终端控制转义序列。"""
    if not text:
        return text
    return _ANSI_RE.sub("", text)


def validate_safe_id(value: Any, label: str = "ID") -> str:
    """校验 ID 类参数（job_id / series_id / batch 等），防止路径穿越与注入。"""
    if not isinstance(value, str) or not value:
        raise ValidationError(f"{label} 必须为非空字符串")
    if "\x00" in value or ".." in value:
        raise ValidationError(f"{label} 包含非法字符或路径片段: {value!r}")
    if not _SAFE_ID_RE.fullmatch(value):
        raise ValidationError(
            f"{label} 格式非法（仅允许字母/数字开头及字母、数字、_、.、-，长度 1~128）: {value!r}"
        )
    return value


def is_sensitive_path(rel_path: str) -> bool:
    """检测相对路径是否命中敏感凭据或内部日志黑名单（兼容 Windows 尾部点号/空格规范化）。"""
    if not isinstance(rel_path, str) or not rel_path.strip():
        return False
    normalized = rel_path.replace("\\", "/")
    raw_parts = [p for p in normalized.split("/") if p.strip()]
    if not raw_parts:
        return False

    norm_parts: list[str] = []
    for seg in raw_parts:
        # 保留开头点号（如 .env），仅剥离前后空白及尾部点号/空格，防止 Windows NTFS 规范化绕过
        seg_norm = seg.strip().rstrip(". ").lower()
        if not seg_norm:
            continue
        norm_parts.append(seg_norm)
        if seg_norm in _SENSITIVE_DIRS:
            return True
        if seg_norm == ".env" or seg_norm.startswith(".env."):
            return True
        if "secret" in seg_norm or "token" in seg_norm or "cookie" in seg_norm:
            return True
        if seg_norm.endswith(_SENSITIVE_EXTS):
            return True

    if not norm_parts:
        return False
    return False


def safe_resolve_under(base_dir: Path, rel_path: str) -> Path:
    """将相对路径安全解析到 base_dir 之下，严格拦截盘符、ADS、UNC、尾部点号空格及路径穿越。"""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise PathSecurityError("路径不能为空")
    if any(ord(ch) < 32 for ch in rel_path):
        raise PathSecurityError("路径包含非法控制字符")
    if rel_path.startswith("/") or rel_path.startswith("\\"):
        raise PathSecurityError(f"禁止绝对路径或 UNC 路径: {rel_path!r}")
    if ":" in rel_path:
        raise PathSecurityError(f"禁止包含冒号（驱动器路径或 NTFS 备用数据流）: {rel_path!r}")

    probe = Path(rel_path)
    if probe.is_absolute() or probe.drive:
        raise PathSecurityError(f"禁止绝对路径或驱动器路径: {rel_path!r}")

    raw_parts = rel_path.replace("\\", "/").split("/")
    for part in raw_parts:
        if part == "..":
            raise PathSecurityError(f"禁止使用 '..' 上级目录跳转: {rel_path!r}")
        if part and part not in (".", "..") and part != part.rstrip(". "):
            raise PathSecurityError(f"禁止包含 Windows 尾部点号或空格的路径段: {rel_path!r}")

    base_resolved = Path(base_dir).resolve()
    resolved = (base_resolved / rel_path).resolve()
    if not resolved.is_relative_to(base_resolved):
        raise PathSecurityError(f"路径越界，不在允许目录内: {rel_path!r}")
    return resolved


def atomic_write_text(path: Path, content: str) -> None:
    """同目录临时文件 + flush + os.replace() 原子写入 UTF-8 文本，含 Windows 占用短暂重试。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        max_attempts = 15
        for attempt in range(max_attempts):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if attempt >= max_attempts - 1:
                    raise
                time.sleep(0.02)
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def validate_candidates(items: Any) -> list[str]:
    """按 docs/CONTRACT.md 与 SPEC 5.3 节严格校验 candidates.json 数组，返回错误列表。"""
    errors: list[str] = []
    if not isinstance(items, list):
        return ["candidates 顶层必须为 JSON 数组 (list)"]

    seen_ids: set[str] = set()
    for idx, item in enumerate(items):
        prefix = f"第 {idx} 项"
        if not isinstance(item, dict):
            errors.append(f"{prefix} 必须为 JSON 对象 (dict)")
            continue

        cid = item.get("id")
        if not isinstance(cid, str) or not cid.strip():
            errors.append(f"{prefix}: id 必须为非空字符串")
        else:
            prefix = f"第 {idx} 项 (id={cid})"
            if cid in seen_ids:
                errors.append(f"{prefix}: id 重复")
            seen_ids.add(cid)

        source = item.get("source")
        if source not in CANDIDATE_SOURCES:
            errors.append(f"{prefix}: source 非法 ({source!r})，可选: {sorted(CANDIDATE_SOURCES)}")

        url = item.get("url")
        if not _is_valid_http_url(url) or not str(url).strip():
            errors.append(f"{prefix}: url 必须是以 http:// 或 https:// 开头的非空字符串")

        if not isinstance(item.get("title"), str):
            errors.append(f"{prefix}: title 必须为字符串")
        if not isinstance(item.get("author"), str):
            errors.append(f"{prefix}: author 必须为字符串")

        metrics = item.get("metrics")
        if not isinstance(metrics, dict):
            errors.append(f"{prefix}: metrics 必须为对象 (dict)")
        else:
            for int_key in ("views", "likes", "followers"):
                val = metrics.get(int_key)
                if not _is_int_strict(val) or val < 0:
                    errors.append(f"{prefix}: metrics.{int_key} 必须为非负整数（不能为布尔值）")
            ratio = metrics.get("ratio")
            if not _is_finite_number(ratio) or ratio < 0:
                errors.append(f"{prefix}: metrics.ratio 必须为非负有限数值（不能为布尔值）")
            if "comments" in metrics and metrics["comments"] is not None:
                comments = metrics["comments"]
                if not _is_int_strict(comments) or comments < 0:
                    errors.append(f"{prefix}: metrics.comments 必须为非负整数（不能为布尔值）")

        dur = item.get("duration_sec")
        if not _is_finite_number(dur) or dur < 0:
            errors.append(f"{prefix}: duration_sec 必须为非负有限数值（不能为布尔值）")

        pub_at = item.get("published_at")
        if not isinstance(pub_at, str):
            errors.append(f"{prefix}: published_at 必须为字符串")
        elif pub_at.strip() and not _is_valid_iso8601(pub_at.strip()):
            errors.append(f"{prefix}: published_at 不是合法的 ISO8601 时间字符串 ({pub_at!r})")

        route = item.get("route")
        if route not in CANDIDATE_ROUTES:
            errors.append(f"{prefix}: route 非法 ({route!r})，可选: {sorted(CANDIDATE_ROUTES)}")

        score = item.get("score")
        if not _is_finite_number(score):
            errors.append(f"{prefix}: score 必须为有限数值（不能为布尔值）")

        selected = item.get("selected")
        if not isinstance(selected, bool):
            errors.append(f"{prefix}: selected 必须为严格布尔值 true/false")

    return errors


def validate_inbox_content(content: Any) -> tuple[list[str], list[str]]:
    """校验 inbox.txt 文本内容，返回 (errors, urls)。"""
    if not isinstance(content, str):
        return (["inbox 内容必须为字符串"], [])
    raw_bytes = content.encode("utf-8")
    if len(raw_bytes) > MAX_INBOX_BYTES:
        return ([f"inbox 内容过大（{len(raw_bytes)} 字节），上限为 {MAX_INBOX_BYTES} 字节 (512 KB)"], [])

    errors: list[str] = []
    urls: list[str] = []
    for lineno, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if any(ord(ch) < 32 for ch in line):
            errors.append(f"第 {lineno} 行包含非法控制字符")
            continue
        if any(ch.isspace() for ch in stripped):
            errors.append(f"第 {lineno} 行 URL 中不能包含空白字符: {stripped!r}")
            continue
        if not _is_valid_http_url(stripped):
            errors.append(f"第 {lineno} 行必须是以 http:// 或 https:// 开头的链接: {stripped!r}")
            continue
        urls.append(stripped)

    return errors, urls


def validate_meta_dict(meta: Any, job_dir: Path | None = None) -> tuple[list[str], list[str]]:
    """校验 meta.json 对象，与 docs/CONTRACT.md 和 publish/models.py 对齐，返回 (errors, warnings)。"""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(meta, dict):
        return (["meta 顶层必须为 JSON 对象 (dict)"], [])

    for field in REQUIRED_META_FIELDS:
        if field not in meta:
            errors.append(f"缺少必填字段: {field}")

    job_id = meta.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        errors.append("job_id 必须为非空字符串")
    elif job_dir is not None and job_id != job_dir.name:
        warnings.append(f"job_id={job_id!r} 与目录名 {job_dir.name!r} 不一致")

    track = meta.get("track")
    if track not in META_TRACKS:
        errors.append(f"track 非法 ({track!r})，必须为 'A' 或 'E'")

    route = meta.get("route")
    if route not in META_ROUTES:
        errors.append(f"route 非法 ({route!r})，可选: {sorted(META_ROUTES)}")

    for str_field in ("title_en", "title_zh", "desc_en", "desc_zh", "source_url"):
        if str_field in meta and not isinstance(meta[str_field], str):
            errors.append(f"{str_field} 必须为字符串")

    for tags_field in ("tags_en", "tags_zh"):
        val = meta.get(tags_field)
        if tags_field in meta and not (isinstance(val, list) and all(isinstance(x, str) for x in val)):
            errors.append(f"{tags_field} 必须为字符串数组 (list[str])")

    if "ai_generated" in meta and not isinstance(meta["ai_generated"], bool):
        errors.append("ai_generated 必须为严格布尔值 true/false")

    # 顶层视频路径强校验
    vp = meta.get("video_path")
    if not isinstance(vp, str) or not vp.strip():
        errors.append("video_path 必须为非空字符串")
    elif job_dir is not None:
        try:
            resolved_video = safe_resolve_under(job_dir, vp)
        except PathSecurityError as exc:
            errors.append(f"video_path 非法: {exc}")
        else:
            if not resolved_video.is_file():
                errors.append(f"video_path 指向的视频文件不存在: {vp}")
            elif resolved_video.stat().st_size == 0:
                errors.append(f"video_path 指向的视频文件为空: {vp}")
            elif resolved_video.suffix.lower() not in VIDEO_EXTS:
                warnings.append(f"视频扩展名 {resolved_video.suffix!r} 不常见，平台可能拒绝")

    # 顶层封面及双语扩展路径校验
    for media_key, is_video in (
        ("cover_path", False),
        ("video_path_en", True),
        ("video_path_zh", True),
        ("cover_path_en", False),
        ("cover_path_zh", False),
    ):
        if media_key not in meta:
            continue
        val = meta[media_key]
        if val is None:
            if media_key == "cover_path":
                errors.append("cover_path 必须为字符串（无封面可为空字符串 ''）")
            continue
        if not isinstance(val, str):
            errors.append(f"{media_key} 必须为字符串")
            continue
        if val.strip() and job_dir is not None:
            try:
                resolved_media = safe_resolve_under(job_dir, val)
            except PathSecurityError as exc:
                errors.append(f"{media_key} 非法: {exc}")
            else:
                if not resolved_media.is_file():
                    warnings.append(f"{media_key} 指向的文件不存在: {val}")
                else:
                    allowed_exts = VIDEO_EXTS if is_video else COVER_EXTS
                    if resolved_media.suffix.lower() not in allowed_exts:
                        warnings.append(f"{media_key} 扩展名 {resolved_media.suffix!r} 不常见")

    # targets 校验
    targets = meta.get("targets")
    if not isinstance(targets, list) or len(targets) == 0:
        errors.append("targets 必须为非空数组")
        return errors, warnings

    seen_pairs: set[tuple[str, str]] = set()
    for idx, tgt in enumerate(targets):
        label = f"targets[{idx}]"
        if not isinstance(tgt, dict):
            errors.append(f"{label} 必须为对象 (dict)")
            continue

        platform = tgt.get("platform")
        account = tgt.get("account")
        label = f"targets[{idx}] ({platform}/{account})"

        if platform not in META_PLATFORMS:
            errors.append(f"{label}: platform 非法 ({platform!r})，可选: {sorted(META_PLATFORMS)}")

        if not isinstance(account, str) or not account.strip():
            errors.append(f"{label}: account 必须为非空字符串")

        lang = tgt.get("lang")
        if lang not in META_LANGS:
            errors.append(f"{label}: lang 必须为 'en' 或 'zh'，实际为 {lang!r}")
        else:
            title_val = meta.get(f"title_{lang}")
            if not isinstance(title_val, str) or not title_val.strip():
                errors.append(f"{label}: lang={lang} 但对应 title_{lang} 为空")
            expected = EXPECTED_PLATFORM_LANG.get(str(platform))
            if expected and expected != lang:
                warnings.append(f"{label}: 平台通常使用 lang={expected}，当前为 {lang}")

        if "publish_at" not in tgt:
            errors.append(f"{label}: 缺少 publish_at 字段（立即发布请填 null）")
        else:
            pub_at = tgt.get("publish_at")
            if pub_at not in (None, ""):
                if not isinstance(pub_at, str) or not _is_valid_iso8601(pub_at):
                    errors.append(f"{label}: publish_at 必须为 null 或合法 ISO8601 字符串，实际为 {pub_at!r}")

        if isinstance(platform, str) and isinstance(account, str):
            pair = (platform, account)
            if pair in seen_pairs:
                warnings.append(f"{label}: 同一平台与账号在 targets 中重复出现")
            seen_pairs.add(pair)

        # target 级别可选媒体路径沙箱校验
        for tgt_media_key in ("video_path", "cover_path"):
            if tgt_media_key in tgt and tgt[tgt_media_key] is not None:
                tval = tgt[tgt_media_key]
                if not isinstance(tval, str):
                    errors.append(f"{label}: {tgt_media_key} 必须为字符串")
                elif tval.strip() and job_dir is not None:
                    try:
                        resolved_t = safe_resolve_under(job_dir, tval)
                    except PathSecurityError as exc:
                        errors.append(f"{label}: {tgt_media_key} 非法: {exc}")
                    else:
                        if not resolved_t.is_file():
                            warnings.append(f"{label}: {tgt_media_key} 指向的文件不存在: {tval}")

    return errors, warnings
