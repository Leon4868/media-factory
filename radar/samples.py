"""内置离线样例（按 now 动态生成时间戳）。

返回的是各平台“原始响应”结构，经真实解析器处理，因此离线自测也能覆盖解析/过滤逻辑。
所有数据均为虚构，仅用于无网络自测。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _ts(now: datetime, days: float) -> int:
    return int((now - timedelta(days=days)).timestamp())


def _iso(now: datetime, days: float) -> str:
    return (now - timedelta(days=days)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


# ------------------------------------------------------------ Reddit
def _rpost(now, pid, title, ups, days, *, sub, video=True, dur=25, nsfw=False, comments=500,
           subs=5_000_000, domain="v.redd.it", author="sample_user"):
    d = {"id": pid, "title": title, "author": author, "ups": ups, "score": ups,
         "num_comments": comments, "created_utc": _ts(now, days), "is_video": video,
         "domain": domain if video else "i.redd.it", "over_18": nsfw, "subreddit": sub,
         "subreddit_subscribers": subs, "permalink": f"/r/{sub}/comments/{pid}/sample/",
         "url": f"https://v.redd.it/{pid}" if video else f"https://i.redd.it/{pid}.jpg",
         "thumbnail": "self"}
    if video:
        d["media"] = {"reddit_video": {"duration": dur}}
    return {"kind": "t3", "data": d}


def reddit_listings(now: datetime) -> dict:
    return {
        "oddlysatisfying": {"data": {"children": [
            _rpost(now, "s1a", "Perfectly sliced soap cube ASMR", 86000, 4, sub="oddlysatisfying", dur=22, comments=1200),
            _rpost(now, "s1b", "A still image post (should be dropped)", 90000, 2, sub="oddlysatisfying", video=False),
            _rpost(now, "s1c", "Low-upvote clip (should be dropped)", 120, 3, sub="oddlysatisfying"),
        ]}},
        "Unexpected": {"data": {"children": [
            _rpost(now, "s2a", "Cat photobombs a live weather report", 54000, 6, sub="Unexpected", dur=14, comments=2100, subs=7_000_000),
            _rpost(now, "s2b", "NSFW clip (should be dropped)", 70000, 2, sub="Unexpected", nsfw=True),
            _rpost(now, "s2c", "Too old clip (should be dropped)", 60000, 40, sub="Unexpected"),
        ]}},
        "aivideo": {"data": {"children": [
            _rpost(now, "s3a", "Veo 3 made this 8s street food cinematic", 15000, 9, sub="aivideo", dur=8, comments=400, subs=600_000),
            _rpost(now, "s3b", "Linked YouTube short of capybara hot spring", 9800, 5, sub="aivideo",
                   domain="youtube.com", dur=0, subs=600_000),
        ]}},
    }


# ------------------------------------------------------------ Bilibili
def _bitem(now, bvid, title, view, dur, days, *, like=None, mid=1001, name="样例UP主", tname="动物圈"):
    like = like if like is not None else view // 20
    return {"aid": abs(hash(bvid)) % 10**8, "bvid": bvid, "title": title, "pic": "//i0.hdslb.com/bfs/archive/sample.jpg",
            "duration": dur, "pubdate": _ts(now, days), "tname": tname,
            "owner": {"mid": mid, "name": name},
            "stat": {"view": view, "like": like, "coin": like // 4, "favorite": like // 3,
                     "share": like // 10, "reply": like // 20, "danmaku": 300}}


def bilibili_payloads(now: datetime) -> dict:
    return {
        "热门": {"code": 0, "message": "0", "data": {"list": [
            _bitem(now, "BV1sample001", "猫咪第一次见到扫地机器人的反应", 2_300_000, 32, 5, tname="动物圈"),
            _bitem(now, "BV1sample002", "长视频不该入选（120 秒）", 3_000_000, 120, 3),
            _bitem(now, "BV1sample003", "播放太低不该入选", 800, 20, 2),
        ]}},
        "动物圈": {"code": 0, "message": "0", "data": {"list": [
            _bitem(now, "BV1sample001", "猫咪第一次见到扫地机器人的反应", 2_300_000, 32, 5),   # 与热门重复
            _bitem(now, "BV1sample004", "柴犬学会自己开门", 980_000, 18, 11, mid=1002, name="柴犬日记"),
        ]}},
        "手工": {"code": 0, "message": "0", "data": {"list": [
            _bitem(now, "BV1sample005", "一根竹子做成的迷你水车", 640_000, 45, 20, mid=1003, name="手作小屋", tname="手工"),
        ]}},
    }


BILI_FOLLOWERS = {1001: 85_000, 1002: 420_000, 1003: 12_000, 2001: 50_000, 3001: 20_000}


def bilibili_precious(now: datetime) -> dict:
    """/x/web-interface/popular/precious 响应结构（历年入站必刷）。"""
    return {"code": 0, "message": "0", "data": {"list": [
        _bitem(now, "BV1prec0001", "历年镇站手工神作", 8_000_000, 42, 400, mid=1003, name="手作小屋", tname="手工"),
    ]}}


def bilibili_search(now: datetime) -> dict:
    """/x/web-interface/wbi/search/type 响应结构。"""
    return {"code": 0, "message": "0", "data": {"result": [
        {"bvid": "BV1srch0001", "title": "<em class=\"keyword\">解压</em>钢珠物理模拟",
         "duration": "0:28", "pubdate": _ts(now, 8), "play": 650_000, "like": 42_000, "review": 1200,
         "author": "样例物理号", "mid": 3001, "typename": "科学科普", "pic": "//i0.hdslb.com/s.jpg"},
        {"bvid": "BV1srch0002", "title": "太长不该入选",
         "duration": "3:10", "pubdate": _ts(now, 4), "play": 900_000, "like": 10_000, "review": 50,
         "author": "长视频UP", "mid": 3002, "typename": "科学科普", "pic": ""},
    ]}}


def _sarc(now, bvid, title, view, dur, days):
    return {"aid": abs(hash(bvid)) % 10**8, "bvid": bvid, "title": title, "pubdate": _ts(now, days),
            "ctime": _ts(now, days), "duration": dur, "pic": "http://i0.hdslb.com/bfs/archive/up.jpg",
            "stat": {"view": view}, "upMid": 2001}


def bilibili_space_series(now: datetime) -> dict:
    """/x/series/recArchivesByKeywords 响应结构（UP 主公开投稿列表，只有播放量）。"""
    return {"code": 0, "message": "0", "data": {"archives": [
        _sarc(now, "BV1upsmpl01", "用废旧作业本做了一台小风车", 400_000, 38, 6),       # 入选：ratio 8
        _sarc(now, "BV1upsmpl02", "长视频不该入选（3 分钟）", 900_000, 185, 4),
        _sarc(now, "BV1upsmpl03", "播放/粉丝比太低不该入选", 12_000, 25, 3),     # ratio 0.24
        _sarc(now, "BV1upsmpl04", "太旧不该入选", 2_000_000, 30, 45),
        _sarc(now, "BV1upsmpl05", "60 秒刚好入选的童年玩具复刻", 90_000, 60, 12),  # 入选：ratio 1.8
    ]}}


def bilibili_space_wbi(now: datetime) -> dict:
    """/x/space/wbi/arc/search 响应结构（length 为 mm:ss 字符串）。"""
    return {"code": 0, "message": "0", "data": {"list": {"vlist": [
        {"bvid": "BV1wbismp01", "title": "磁流体慢动作", "length": "00:45", "created": _ts(now, 5),
         "play": 300_000, "comment": 900, "pic": "//i0.hdslb.com/x.jpg", "author": "样例实验UP"},
        {"bvid": "BV1wbismp02", "title": "一小时长视频", "length": "61:05", "created": _ts(now, 5),
         "play": 300_000, "comment": 900, "pic": "", "author": "样例实验UP"},
    ]}}}


# ------------------------------------------------------------ YouTube
def youtube_rss(now: datetime) -> str:
    def entry(vid, title, views, likes, days):
        return f"""  <entry>
    <id>yt:video:{vid}</id><yt:videoId>{vid}</yt:videoId><yt:channelId>UCsample0000000000000000</yt:channelId>
    <title>{title}</title>
    <link rel="alternate" href="https://www.youtube.com/shorts/{vid}"/>
    <author><name>Sample Channel</name></author>
    <published>{_iso(now, days)}</published><updated>{_iso(now, days)}</updated>
    <media:group><media:title>{title}</media:title>
      <media:thumbnail url="https://i.ytimg.com/vi/{vid}/hqdefault.jpg" width="480" height="360"/>
      <media:community><media:starRating count="{likes}" average="5.00" min="1" max="5"/>
        <media:statistics views="{views}"/></media:community></media:group>
  </entry>"""
    entries = "\n".join([
        entry("smpl0000001", "I built a giant domino spiral &amp; it worked", 4_800_000, 310_000, 9),
        entry("smpl0000002", "Normal day vlog short", 210_000, 9_000, 6),
        entry("smpl0000003", "Another average short", 180_000, 8_000, 12),
        entry("smpl0000004", "Old viral (outside window)", 9_000_000, 500_000, 50),
        entry("smpl0000005", "Tiny views short", 900, 20, 3),
        entry("smpl0000006", "Baseline short", 150_000, 6_000, 15),
    ])
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
  <title>Sample Channel</title>
{entries}
</feed>"""


def youtube_api_items(now: datetime):
    videos = [
        {"id": "apismpl0001", "snippet": {"channelId": "UCapi1", "channelTitle": "Tiny Pet Channel",
                                          "title": "Hamster eats a burrito (API sample)", "publishedAt": _iso(now, 4),
                                          "thumbnails": {"high": {"url": ""}}},
         "statistics": {"viewCount": "3200000", "likeCount": "210000", "commentCount": "4100"},
         "contentDetails": {"duration": "PT28S"}},
        {"id": "apismpl0002", "snippet": {"channelId": "UCapi1", "channelTitle": "Tiny Pet Channel",
                                          "title": "Too long video (dropped)", "publishedAt": _iso(now, 4)},
         "statistics": {"viewCount": "5000000", "likeCount": "1000", "commentCount": "10"},
         "contentDetails": {"duration": "PT8M10S"}},
    ]
    channels = {"UCapi1": {"id": "UCapi1", "statistics": {"subscriberCount": "45000"}}}
    return videos, channels


# ------------------------------------------------------------ manual(yt-dlp)
def ytdlp_infos(now: datetime):
    return [
        ("https://www.youtube.com/watch?v=manual00001",
         {"id": "manual00001", "extractor_key": "Youtube", "title": "Manual pick: robot arm folds a paper crane",
          "uploader": "Maker Lab", "view_count": 1_200_000, "like_count": 88_000, "comment_count": 2300,
          "channel_follower_count": 150_000, "duration": 41, "timestamp": _ts(now, 12),
          "webpage_url": "https://www.youtube.com/watch?v=manual00001", "thumbnail": ""}),
        ("https://www.bilibili.com/video/BV1manual002",
         {"id": "BV1manual002", "extractor_key": "BiliBili", "title": "手动添加：传统榫卯小凳 30 秒",
          "uploader": "木工老刘", "view_count": 560_000, "like_count": 41_000, "comment_count": 900,
          "duration": 30, "upload_date": (now - timedelta(days=15)).strftime("%Y%m%d"),
          "webpage_url": "https://www.bilibili.com/video/BV1manual002", "thumbnail": ""}),
    ]
