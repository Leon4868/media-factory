from radar import samples
from radar.sources import bilibili, manual, reddit, youtube


# ------------------------------------------------------------ Reddit
def test_reddit_filters_and_fields(now, cfg):
    out = []
    for sub, listing in samples.reddit_listings(now).items():
        out += reddit.parse_listing(listing, cfg, now, sub)
    ids = {c["id"] for c in out}
    assert ids == {"reddit_s1a", "reddit_s2a", "reddit_s3a", "reddit_s3b"}
    # 图片帖 / 低赞 / NSFW / 过旧 均被过滤
    c = next(c for c in out if c["id"] == "reddit_s1a")
    assert c["source"] == "reddit" and c["route"] == "overseas_to_cn"
    assert c["url"].startswith("https://www.reddit.com/r/oddlysatisfying/comments/s1a")
    assert c["duration_sec"] == 22 and c["metrics"]["likes"] == 86000
    assert c["metrics"]["views"] == 0 and c["metrics"]["ratio"] > 0
    assert "track_a_inspiration" in c["tags"] and c["selected"] is False


def test_reddit_min_ups_configurable(now, cfg):
    cfg = {**cfg, "reddit": {**cfg["reddit"], "min_ups": 60000}}
    out = reddit.parse_listing(samples.reddit_listings(now)["oddlysatisfying"], cfg, now)
    assert [c["id"] for c in out] == ["reddit_s1a"]


def test_reddit_is_video_post():
    assert reddit.is_video_post({"is_video": True})
    assert reddit.is_video_post({"domain": "v.redd.it"})
    assert reddit.is_video_post({"url": "https://x.com/a.MP4?x=1"})
    assert reddit.is_video_post({"crosspost_parent_list": [{"is_video": True}]})
    assert not reddit.is_video_post({"domain": "i.redd.it", "url": "https://i.redd.it/a.jpg"})


def test_reddit_thumbnail_unescapes_preview():
    d = {"preview": {"images": [{"source": {"url": "https://p/x?a=1&amp;b=2", "width": 1920},
                                 "resolutions": []}]}}
    assert reddit._thumbnail(d) == "https://p/x?a=1&b=2"


# ------------------------------------------------------------ Bilibili
def test_bilibili_filters_duration_and_views(now, cfg):
    out = []
    for zone, payload in samples.bilibili_payloads(now).items():
        out += bilibili.parse_items(bilibili._check(payload, zone), cfg, now, zone)
    ids = [c["id"] for c in out]
    assert "bilibili_BV1sample002" not in ids        # 120s 太长
    assert "bilibili_BV1sample003" not in ids        # 播放太低
    assert set(ids) == {"bilibili_BV1sample001", "bilibili_BV1sample004", "bilibili_BV1sample005"} \
        or ids.count("bilibili_BV1sample001") == 2   # 热门与动物圈重复，留给 dedupe 处理
    c = out[0]
    assert c["route"] == "cn_to_overseas" and c["url"].startswith("https://www.bilibili.com/video/BV")
    assert c["thumbnail"].startswith("https://")


def test_bilibili_offline_dedups_and_followers(now, cfg):
    out = bilibili.fetch_offline(cfg, now)
    assert len({c["id"] for c in out}) == len(out) == 6
    assert "bilibili_BV1srch0001" in {c["id"] for c in out}
    assert "bilibili_BV1srch0002" not in {c["id"] for c in out}  # 超出 60s 过滤
    assert all("_mid" not in c for c in out)
    c = next(c for c in out if c["id"] == "bilibili_BV1sample001")
    assert c["metrics"]["followers"] == 85_000
    assert abs(c["metrics"]["ratio"] - 2_300_000 / 85_000) < 0.01 and c["ratio_basis"] == "followers"


def test_bilibili_api_error_code_raises():
    import pytest
    with pytest.raises(RuntimeError, match="-412"):
        bilibili._check({"code": -412, "message": "请求被拦截"}, "popular")


def test_bilibili_tolerates_malformed_items(now, cfg):
    items = [{"bvid": "BV1ok", "title": "t", "duration": 20, "pubdate": 1,
              "stat": {"view": 99999999, "like": 9999999}},
             {"title": "no bvid"}, {"bvid": "BV1bad", "duration": "abc"}, {}]
    out = bilibili.parse_items(items, {**cfg, "bilibili": {**cfg["bilibili"], "max_age_days": 10**6}}, now)
    assert [c["id"] for c in out] == ["bilibili_BV1ok"]


# ------------------------------------------------------------ YouTube
def test_youtube_rss_parse(now):
    entries = youtube.parse_rss(samples.youtube_rss(now))
    assert len(entries) == 6
    e = entries[0]
    assert e["video_id"] == "smpl0000001" and e["views"] == 4_800_000 and e["likes"] == 310_000
    assert e["title"] == "I built a giant domino spiral & it worked"
    assert e["thumbnail"].endswith("hqdefault.jpg")


def test_youtube_rss_candidates_use_channel_median(now, cfg):
    cands = youtube.candidates_from_rss(youtube.parse_rss(samples.youtube_rss(now)), cfg, now, shorts_only=True)
    ids = {c["id"] for c in cands}
    assert "youtube_smpl0000001" in ids
    assert "youtube_smpl0000004" not in ids          # 超出 max_age_days
    assert "youtube_smpl0000005" not in ids          # 播放太低
    c = next(c for c in cands if c["id"] == "youtube_smpl0000001")
    assert c["ratio_basis"] == "channel_median" and c["metrics"]["ratio"] > 3
    assert c["url"] == "https://www.youtube.com/shorts/smpl0000001"
    assert c["route"] == "overseas_to_cn"


def test_youtube_feed_url():
    assert youtube.feed_url("UCabc123", True).endswith("playlist_id=UUSHabc123")
    assert youtube.feed_url("UCabc123", False).endswith("channel_id=UCabc123")


def test_youtube_iso_duration():
    assert youtube.parse_iso_duration("PT28S") == 28
    assert youtube.parse_iso_duration("PT1M5S") == 65
    assert youtube.parse_iso_duration("PT1H") == 3600
    assert youtube.parse_iso_duration("garbage") == 0


def test_youtube_api_candidates(now, cfg):
    vids, chans = samples.youtube_api_items(now)
    out = youtube.candidates_from_api(vids, chans, cfg, now)
    assert [c["id"] for c in out] == ["youtube_apismpl0001"]     # 8 分钟的被丢弃
    c = out[0]
    assert c["metrics"]["followers"] == 45_000
    assert abs(c["metrics"]["ratio"] - 3_200_000 / 45_000) < 0.01
    assert c["duration_sec"] == 28


# ------------------------------------------------------------ manual
def test_manual_read_inbox(tmp_path):
    f = tmp_path / "inbox.txt"
    f.write_text("\ufeff# 注释\n\nhttps://a.com/1\n  https://b.com/2  \nhttps://a.com/1\nhttps://c.com/3 # 行尾注释\n",
                 encoding="utf-8")
    assert manual.read_inbox(f) == ["https://a.com/1", "https://b.com/2", "https://c.com/3"]
    assert manual.read_inbox(tmp_path / "nope.txt") == []


def test_manual_candidate_from_ytdlp_info(now):
    (url, info), (url2, info2) = samples.ytdlp_infos(now)
    c = manual.candidate_from_info(info, url)
    assert c["source"] == "manual" and c["selected"] is True and c["route"] == "overseas_to_cn"
    assert c["id"] == "manual_youtube_manual00001" and c["duration_sec"] == 41
    assert c["metrics"]["followers"] == 150_000 and abs(c["metrics"]["ratio"] - 8.0) < 1e-6
    c2 = manual.candidate_from_info(info2, url2)
    assert c2["route"] == "cn_to_overseas" and c2["published_at"].startswith(str(now.year - 0)[:2])


def test_manual_fetch_with_fake_runner_and_fallback(tmp_path, now, cfg):
    inbox = tmp_path / "inbox.txt"
    inbox.write_text("https://www.youtube.com/watch?v=manual00001\nhttps://broken.example/x\n", encoding="utf-8")
    info = samples.ytdlp_infos(now)[0][1]

    def runner(url, timeout):
        if "broken" in url:
            raise RuntimeError("Unsupported URL")
        return info

    out = manual.fetch(cfg, inbox, now, runner=runner)
    assert len(out) == 2 and all(c["selected"] for c in out)
    assert out[1]["tags"] == ["manual", "no_meta"] and out[1]["id"].startswith("manual_")
