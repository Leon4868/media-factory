"""YouTube 来源：(a) 免费 RSS（遇 403/404 时可降级公开频道页）；(b) 可选 Data API v3。route=overseas_to_cn。"""
from __future__ import annotations

import json
import logging
import re
import statistics
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from ..models import age_days, compute_ratio, make_candidate, to_int

log = logging.getLogger("radar.youtube")

NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "m": "http://search.yahoo.com/mrss/"}
RSS_URL = "https://www.youtube.com/feeds/videos.xml"
API = "https://www.googleapis.com/youtube/v3"
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
WEB_HEADERS = {"Accept-Language": "en-US,en;q=0.9", "User-Agent": WEB_UA}

RSS_DEFAULTS = {"enabled": True, "mode": "auto", "channels": [], "shorts_only": True,
                "max_age_days": 30, "min_views": 10000, "min_ratio": 1.0}
API_DEFAULTS = {"api_key": "", "keywords": [], "days": 7, "max_results": 25,
                "max_duration_sec": 60, "min_views": 50000, "region_code": ""}

_INIT_DATA_RE = re.compile(r"var ytInitialData\s*=\s*(\{.*?\});</script>", re.DOTALL)
_COUNT_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(k|thousand|m|million|b|billion)?\b", re.I)
_REL_RE = re.compile(r"(\d+)\s*(sec|second|min|minute|hr|hour|day|d|wk|week|w|mo|month|yr|year)s?\s*ago", re.I)


def _ycfg(cfg: dict) -> dict:
    y = cfg.get("youtube") or {}
    return {"enabled": y.get("enabled", True),
            "rss": {**RSS_DEFAULTS, **(y.get("rss") or {})},
            "api": {**API_DEFAULTS, **(y.get("api") or {})}}


# ---------------------------------------------------------------- RSS
def feed_url(channel_id: str, shorts_only: bool) -> str:
    """shorts_only 时使用 UUSH 播放列表（频道 Shorts 专属列表），否则用频道 feed。"""
    if shorts_only and channel_id.startswith("UC"):
        return f"{RSS_URL}?playlist_id=UUSH{channel_id[2:]}"
    return f"{RSS_URL}?channel_id={channel_id}"


def channel_web_url(channel_id: str, shorts_only: bool) -> str:
    tab = "shorts" if shorts_only else "videos"
    return f"https://www.youtube.com/channel/{channel_id}/{tab}"


def parse_count_text(text: str) -> int:
    """'16K views' / '2.3M' / '16 thousand views' -> 整数。"""
    m = _COUNT_RE.search((text or "").strip())
    if not m:
        return 0
    num = float(m.group(1).replace(",", ""))
    unit = (m.group(2) or "").lower()
    mult = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000,
            "b": 1_000_000_000, "billion": 1_000_000_000}.get(unit, 1)
    return int(round(num * mult))


def parse_relative_time(text: str, now: datetime) -> str:
    """'2 weeks ago' / '1mo ago' -> ISO8601。无法解析返回空串。"""
    m = _REL_RE.search(text or "")
    if not m:
        return ""
    n = int(m.group(1))
    u = m.group(2).lower()
    if u.startswith(("sec",)):
        sec = n
    elif u.startswith(("min",)):
        sec = n * 60
    elif u.startswith(("hr", "hour")):
        sec = n * 3600
    elif u in ("d", "day"):
        sec = n * 86400
    elif u in ("w", "wk", "week"):
        sec = n * 7 * 86400
    elif u in ("mo", "month"):
        sec = n * 30 * 86400
    else:
        sec = n * 365 * 86400
    return (now - timedelta(seconds=sec)).astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_duration_text(text: str) -> int:
    """'2:13' / '1:02:03' -> 秒数。"""
    parts = str(text or "").strip().split(":")
    try:
        sec = 0
        for p in parts:
            sec = sec * 60 + int(p)
        return sec
    except ValueError:
        return 0


def parse_channel_html(html_text: str, now: datetime, fallback_author: str = "", limit: int = 15) -> list[dict]:
    """解析 YouTube 频道页 (/shorts 或 /videos) 的 ytInitialData，返回与 parse_rss 兼容的条目。"""
    m = _INIT_DATA_RE.search(html_text or "")
    if not m:
        raise ValueError("频道页未找到 ytInitialData")
    data = json.loads(m.group(1))
    author = (((data.get("metadata") or {}).get("channelMetadataRenderer") or {}).get("title")
              or fallback_author or "")
    tabs = (((data.get("contents") or {}).get("twoColumnBrowseResultsRenderer") or {}).get("tabs")) or []
    contents = []
    for t in tabs:
        tr = (t or {}).get("tabRenderer") or {}
        if tr.get("selected") or (tr.get("content") or {}).get("richGridRenderer"):
            grid = (tr.get("content") or {}).get("richGridRenderer") or {}
            if tr.get("selected") and grid:
                contents = grid.get("contents") or []
                break
            if not contents and grid:
                contents = grid.get("contents") or []

    out: list[dict] = []
    for item in contents:
        if len(out) >= limit:
            break
        node = (item or {}).get("richItemRenderer", {}).get("content") or {}
        if "shortsLockupViewModel" in node:
            sl = node["shortsLockupViewModel"]
            vid = ((sl.get("onTap") or {}).get("innertubeCommand") or {}).get("reelWatchEndpoint", {}).get("videoId")
            if not vid:
                eid = sl.get("entityId") or ""
                vid = eid.rsplit("shorts-shelf-item-", 1)[-1] if "shorts-shelf-item-" in eid else ""
            if not vid:
                continue
            ov = sl.get("overlayMetadata") or {}
            title = (ov.get("primaryText") or {}).get("content") or ""
            parts = (ov.get("secondRow") or {}).get("metadataParts") or []
            vtxt = (parts[0].get("text") or {}).get("content", "") if parts else ""
            if not vtxt and sl.get("accessibilityText"):
                vtxt = sl["accessibilityText"].rsplit(",", 1)[-1]
            if not title and sl.get("accessibilityText"):
                title = sl["accessibilityText"].rsplit(",", 1)[0]
            out.append({
                "video_id": vid, "title": title, "author": author, "published": "",
                "views": parse_count_text(vtxt), "likes": 0, "duration_sec": 0,
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "from_web": True,
            })
        elif "lockupViewModel" in node:
            lv = node["lockupViewModel"]
            vid = lv.get("contentId") or ""
            if not vid:
                continue
            meta = (lv.get("metadata") or {}).get("lockupMetadataViewModel") or {}
            title = (meta.get("title") or {}).get("content") or ""
            rows = ((meta.get("metadata") or {}).get("contentMetadataViewModel") or {}).get("metadataRows") or []
            views, pub = 0, ""
            for row in rows:
                for part in (row or {}).get("metadataParts") or []:
                    txt = (part.get("text") or {}).get("content") or ""
                    if not txt:
                        continue
                    if "ago" in txt.lower():
                        pub = pub or parse_relative_time(txt, now)
                    elif not views and (parse_count_text(txt) > 0 or "view" in (part.get("accessibilityLabel") or "").lower()):
                        views = parse_count_text(part.get("accessibilityLabel") or txt)
            dur = 0
            overlays = ((lv.get("contentImage") or {}).get("thumbnailViewModel") or {}).get("overlays") or []
            for ov in overlays:
                for b in (ov.get("thumbnailBottomOverlayViewModel") or {}).get("badges") or []:
                    bt = (b.get("thumbnailBadgeViewModel") or {}).get("text") or ""
                    if ":" in bt:
                        dur = parse_duration_text(bt)
                        break
            out.append({
                "video_id": vid, "title": title, "author": author, "published": pub,
                "views": views, "likes": 0, "duration_sec": dur,
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "from_web": True,
            })
        elif "videoRenderer" in node:
            vr = node["videoRenderer"]
            vid = vr.get("videoId") or ""
            if not vid:
                continue
            runs = (vr.get("title") or {}).get("runs") or []
            title = (vr.get("title") or {}).get("simpleText") or (runs[0].get("text", "") if runs else "")
            vtxt = (vr.get("viewCountText") or {}).get("simpleText") or ""
            ptxt = (vr.get("publishedTimeText") or {}).get("simpleText") or ""
            ltxt = (vr.get("lengthText") or {}).get("simpleText") or ""
            out.append({
                "video_id": vid, "title": title, "author": author,
                "published": parse_relative_time(ptxt, now),
                "views": parse_count_text(vtxt), "likes": 0, "duration_sec": parse_duration_text(ltxt),
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "from_web": True,
            })
    return out


def parse_rss(xml_text: str) -> list[dict]:
    """把 Atom feed 解析成原始条目（含播放量/点赞数，RSS 无时长与粉丝数）。"""
    root = ET.fromstring(xml_text)
    out = []
    for e in root.findall("a:entry", NS):
        vid = e.findtext("yt:videoId", default="", namespaces=NS)
        if not vid:
            continue
        grp = e.find("m:group", NS)
        stats = grp.find("m:community/m:statistics", NS) if grp is not None else None
        rating = grp.find("m:community/m:starRating", NS) if grp is not None else None
        thumb = grp.find("m:thumbnail", NS) if grp is not None else None
        out.append({
            "video_id": vid,
            "title": e.findtext("a:title", default="", namespaces=NS),
            "author": e.findtext("a:author/a:name", default="", namespaces=NS),
            "published": e.findtext("a:published", default="", namespaces=NS),
            "views": to_int(stats.get("views")) if stats is not None else 0,
            "likes": to_int(rating.get("count")) if rating is not None else 0,
            "thumbnail": thumb.get("url", "") if thumb is not None else "",
        })
    return out


def candidates_from_rss(entries: list[dict], cfg: dict, now: datetime, shorts_only: bool | None = None) -> list[dict]:
    """频道内按“播放 / 该频道本批视频播放中位数”算相对表现(ratio)，筛出明显高于常态的爆款。"""
    r = _ycfg(cfg)["rss"]
    shorts_only = r["shorts_only"] if shorts_only is None else shorts_only
    if not entries:
        return []
    median = statistics.median([e["views"] for e in entries]) or 0
    out = []
    for e in entries:
        age = age_days(e["published"], now)
        if age is not None and age > r["max_age_days"]:
            continue
        if e["views"] < r["min_views"]:
            continue
        ratio = round(e["views"] / median, 4) if median > 0 else 0.0
        if ratio < r["min_ratio"]:
            continue
        vid = e["video_id"]
        src_tag = "web" if e.get("from_web") else "rss"
        out.append(make_candidate(
            id=f"youtube_{vid}", source="youtube",
            url=(f"https://www.youtube.com/shorts/{vid}" if shorts_only
                 else f"https://www.youtube.com/watch?v={vid}"),
            title=e["title"], author=e["author"], views=e["views"], likes=e["likes"],
            ratio=ratio, ratio_basis="channel_median",
            duration_sec=e.get("duration_sec", 0), published_at=e["published"], route="overseas_to_cn",
            thumbnail=e["thumbnail"], tags=[src_tag] + (["shorts"] if shorts_only else [])))
    return out


def _channel_list(cfg: dict) -> list[dict]:
    chans = []
    for ch in _ycfg(cfg)["rss"]["channels"] or []:
        if isinstance(ch, str):
            chans.append({"id": ch, "name": ch})
        elif isinstance(ch, dict) and ch.get("id"):
            chans.append(ch)
    return chans


def tag_channel(c: dict, ch: dict) -> dict:
    """把种子频道的赛道标签写入候选：
    - niches：对应 trackA/niches.yaml 的 id（如 impossible_cut）或 science/satisfying 等泛类
    - ai: true -> 加 "AI" 标签
    - track_a（默认同 ai）-> 加 "track_a_inspiration"，供轨道 A 做灵感；route 仍为 overseas_to_cn
    """
    extra = list(ch.get("niches") or [])
    if ch.get("ai"):
        extra.append("AI")
    if ch.get("track_a", bool(ch.get("ai"))):
        extra.append("track_a_inspiration")
    c["tags"] = list(dict.fromkeys((c.get("tags") or []) + extra))
    return c


# ---------------------------------------------------------------- API v3
_DUR_RE = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def parse_iso_duration(s: str) -> int:
    """PT1M5S -> 65；无法解析返回 0。"""
    m = _DUR_RE.match(s or "")
    if not m:
        return 0
    d, h, mi, sec = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + sec


def candidates_from_api(videos: list[dict], channels: dict[str, dict], cfg: dict, now: datetime) -> list[dict]:
    """videos 为 videos.list(snippet,statistics,contentDetails) 的 items；channels: {channelId: channels.list item}。"""
    a = _ycfg(cfg)["api"]
    out = []
    for v in videos:
        sn, st = v.get("snippet") or {}, v.get("statistics") or {}
        dur = parse_iso_duration((v.get("contentDetails") or {}).get("duration", ""))
        views = to_int(st.get("viewCount"))
        if dur <= 0 or dur > a["max_duration_sec"] or views < a["min_views"]:
            continue
        ch = channels.get(sn.get("channelId", "")) or {}
        chs = ch.get("statistics") or {}
        subs = 0 if chs.get("hiddenSubscriberCount") else to_int(chs.get("subscriberCount"))
        thumbs = sn.get("thumbnails") or {}
        thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
        out.append(make_candidate(
            id=f"youtube_{v['id']}", source="youtube",
            url=f"https://www.youtube.com/shorts/{v['id']}",
            title=sn.get("title", ""), author=sn.get("channelTitle", ""),
            views=views, likes=to_int(st.get("likeCount")), comments=to_int(st.get("commentCount")),
            followers=subs, ratio=compute_ratio(views, subs),
            ratio_basis="followers" if subs else "",
            duration_sec=dur, published_at=sn.get("publishedAt", ""), route="overseas_to_cn",
            thumbnail=thumb, tags=["api", "shorts"]))
    return out


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fetch_api(cfg: dict, http, now: datetime) -> list[dict]:
    a = _ycfg(cfg)["api"]
    key = a["api_key"]
    after = (now - timedelta(days=int(a["days"]))).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids: list[str] = []
    for kw in a["keywords"] or []:
        params = {"part": "snippet", "type": "video", "videoDuration": "short", "order": "viewCount",
                  "publishedAfter": after, "q": kw, "maxResults": min(int(a["max_results"]), 50), "key": key}
        if a["region_code"]:
            params["regionCode"] = a["region_code"]
        data = http.get_json(f"{API}/search", params=params)
        ids += [it["id"]["videoId"] for it in data.get("items", []) if (it.get("id") or {}).get("videoId")]
    ids = list(dict.fromkeys(ids))
    videos: list[dict] = []
    for chunk in _chunks(ids, 50):
        videos += http.get_json(f"{API}/videos", params={
            "part": "snippet,statistics,contentDetails", "id": ",".join(chunk), "key": key}).get("items", [])
    ch_ids = list({(v.get("snippet") or {}).get("channelId") for v in videos if (v.get("snippet") or {}).get("channelId")})
    channels: dict[str, dict] = {}
    for chunk in _chunks(ch_ids, 50):
        for it in http.get_json(f"{API}/channels", params={
                "part": "statistics", "id": ",".join(chunk), "key": key}).get("items", []):
            channels[it["id"]] = it
    return candidates_from_api(videos, channels, cfg, now)


# ---------------------------------------------------------------- 入口
def _is_rate_limited(err: Exception) -> bool:
    status = getattr(err, "status", None)
    return status in (403, 429)


def fetch(cfg: dict, http, now: datetime, warnings: list[str] | None = None) -> list[dict]:
    y = _ycfg(cfg)
    out: list[dict] = []
    errors: list[str] = []
    warnings = warnings if warnings is not None else []
    attempted = 0
    if y["rss"]["enabled"]:
        mode = str(y["rss"].get("mode") or "auto").lower()
        use_web = (mode == "web")
        block_streak = 0
        for ch in _channel_list(cfg):
            attempted += 1
            shorts = ch.get("shorts_only", y["rss"]["shorts_only"])
            entries = None
            if not use_web:
                try:
                    xml_text = http.get(feed_url(ch["id"], shorts)).text
                    entries = parse_rss(xml_text)
                    block_streak = 0
                except Exception as e:
                    status = getattr(e, "status", None)
                    if mode == "auto" and status in (403, 429):
                        block_streak += 1
                        use_web = True
                        msg = f"YouTube RSS 遇 HTTP {status} 限频，降级为公开频道页抓取"
                        warnings.append(msg)
                        log.warning(msg)
                    elif mode == "auto" and status == 404:
                        log.info("YouTube RSS %s 返回 404，改试公开频道页", ch["id"])
                    else:
                        errors.append(f"RSS {ch.get('name', ch['id'])}: {e}")
                        log.warning("YouTube RSS 失败 %s: %s", ch["id"], e)
                        if _is_rate_limited(e):
                            block_streak += 1
                            if block_streak >= 3:
                                msg = f"YouTube RSS 连续 {block_streak} 次返回限频/403，停止剩余频道以保护出口 IP"
                                warnings.append(msg)
                                log.warning(msg)
                                break
                        else:
                            block_streak = 0
                        continue
            if entries is None:
                try:
                    html_text = http.get(channel_web_url(ch["id"], shorts), headers=WEB_HEADERS).text
                    entries = parse_channel_html(html_text, now, fallback_author=ch.get("name", ""))
                    block_streak = 0
                except Exception as e:
                    errors.append(f"Web {ch.get('name', ch['id'])}: {e}")
                    log.warning("YouTube 频道页失败 %s: %s", ch["id"], e)
                    if _is_rate_limited(e):
                        block_streak += 1
                        if block_streak >= 3:
                            msg = f"YouTube 连续 {block_streak} 次返回限频/403，停止剩余频道以保护出口 IP"
                            warnings.append(msg)
                            log.warning(msg)
                            break
                    else:
                        block_streak = 0
                    continue
            out += [tag_channel(c, ch) for c in
                    candidates_from_rss(entries, cfg, now, shorts_only=shorts)]
    if y["api"]["api_key"] and y["api"]["keywords"]:
        attempted += 1
        try:
            out += fetch_api(cfg, http, now)
        except Exception as e:
            errors.append(f"API: {e}")
            log.warning("YouTube API 失败：%s", e)
    if not out and errors:
        raise RuntimeError("YouTube 全部失败：" + " | ".join(errors[:3]))
    if errors:
        warnings.extend(errors[:5])
    if attempted == 0:
        log.info("YouTube：未配置对标频道且未填 api_key，跳过")
    return out


def fetch_offline(cfg: dict, now: datetime) -> list[dict]:
    from .. import samples
    out = [tag_channel(c, {"niches": ["impossible_cut"], "ai": True}) for c in
           candidates_from_rss(parse_rss(samples.youtube_rss(now)), cfg, now, shorts_only=True)]
    vids, chans = samples.youtube_api_items(now)
    out += candidates_from_api(vids, chans, cfg, now)
    return out
