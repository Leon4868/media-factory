"""手动来源：读取 inbox.txt（每行一个 URL，# 开头为注释），用 yt-dlp 取元信息。source=manual，默认 selected=true。"""
from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from ..models import compute_ratio, make_candidate, to_int, ts_to_iso

log = logging.getLogger("radar.manual")

CN_HOSTS = ("bilibili.com", "b23.tv", "douyin.com", "iesdouyin.com", "xiaohongshu.com", "xhslink.com",
            "kuaishou.com", "weibo.com", "weibo.cn", "ixigua.com", "qq.com")


def read_inbox(path: Path) -> list[str]:
    """读取 URL 列表：忽略空行与 # 注释（含行尾 # 注释前需有空白），保序去重。"""
    path = Path(path)
    if not path.exists():
        return []
    urls: list[str] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.split(" #", 1)[0].strip()
        if line and line not in urls:
            urls.append(line)
    return urls


def guess_route(url: str) -> str:
    host = (urlparse(url).netloc or "").lower()
    return "cn_to_overseas" if any(host == h or host.endswith("." + h) for h in CN_HOSTS) else "overseas_to_cn"


def _manual_id(url: str, info: dict | None) -> str:
    if info and info.get("id"):
        ext = (info.get("extractor_key") or info.get("extractor") or "web").lower()
        return f"manual_{ext}_{info['id']}"
    return "manual_" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


def _published(info: dict) -> str:
    if info.get("timestamp"):
        return ts_to_iso(info["timestamp"])
    ud = str(info.get("upload_date") or "")
    if len(ud) == 8 and ud.isdigit():
        return datetime(int(ud[:4]), int(ud[4:6]), int(ud[6:]), tzinfo=timezone.utc).isoformat(timespec="seconds")
    return ""


def candidate_from_info(info: dict, url: str, selected: bool = True) -> dict:
    """把 yt-dlp --dump-json 输出转成 candidate。"""
    views = to_int(info.get("view_count"))
    followers = to_int(info.get("channel_follower_count"))
    return make_candidate(
        id=_manual_id(url, info), source="manual", url=info.get("webpage_url") or url,
        title=info.get("title") or url, author=info.get("uploader") or info.get("channel") or "",
        views=views, likes=to_int(info.get("like_count")), comments=to_int(info.get("comment_count")),
        followers=followers, ratio=compute_ratio(views, followers),
        ratio_basis="followers" if followers and views else "",
        duration_sec=info.get("duration") or 0, published_at=_published(info),
        route=guess_route(url), thumbnail=info.get("thumbnail") or "", tags=["manual"], selected=selected)


def fallback_candidate(url: str, selected: bool = True) -> dict:
    """yt-dlp 取不到信息时仍保留，让用户能手动勾选（元信息为空）。"""
    return make_candidate(id=_manual_id(url, None), source="manual", url=url, title=url,
                          route=guess_route(url), tags=["manual", "no_meta"], selected=selected)


def run_ytdlp(url: str, timeout: int = 90, extra_args: list[str] | None = None) -> dict:
    """调用 yt-dlp --dump-json --skip-download；失败抛 RuntimeError（含 stderr 摘要）。"""
    cmd = [sys.executable, "-m", "yt_dlp", "--dump-json", "--skip-download", "--no-playlist",
           "--no-warnings", *(extra_args or []), url]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"yt-dlp 超时（{timeout}s）")
    except FileNotFoundError as e:
        raise RuntimeError(f"无法运行 yt-dlp：{e}")
    if p.returncode != 0:
        raise RuntimeError((p.stderr or "").strip().splitlines()[-1] if (p.stderr or "").strip() else f"yt-dlp 退出码 {p.returncode}")
    first = (p.stdout or "").strip().splitlines()
    if not first:
        raise RuntimeError("yt-dlp 无输出")
    return json.loads(first[0])


def fetch(cfg: dict, inbox: Path, now: datetime, runner=run_ytdlp) -> list[dict]:
    m = cfg.get("manual") or {}
    selected = bool(m.get("selected_by_default", True))
    timeout = int(m.get("timeout_sec", 90))
    extra = [str(a) for a in (m.get("ytdlp_args") or [])]   # 例如 ["--cookies-from-browser", "chrome"]
    out = []
    for url in read_inbox(Path(m.get("inbox_file") or inbox)):
        try:
            info = runner(url, timeout, extra) if extra else runner(url, timeout)
            out.append(candidate_from_info(info, url, selected))
        except Exception as e:
            log.warning("yt-dlp 取元信息失败 %s：%s（保留为无元信息候选）", url, e)
            out.append(fallback_candidate(url, selected))
    return out


def fetch_offline(cfg: dict, now: datetime) -> list[dict]:
    from .. import samples
    selected = bool((cfg.get("manual") or {}).get("selected_by_default", True))
    return [candidate_from_info(info, url, selected) for url, info in samples.ytdlp_infos(now)]
