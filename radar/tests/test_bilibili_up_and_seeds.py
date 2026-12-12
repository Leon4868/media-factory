"""新增能力单测：B站 wbi 签名 / UP 主投稿抓取与降级 / 每周必看 / 代理规则 / YouTube 赛道标签。全部用假 http，不访问外网。"""
import pytest

from radar import samples
from radar.net import Http, HttpError
from radar.sources import bilibili, youtube


# ------------------------------------------------------------ wbi
def test_wbi_sign_matches_public_vector():
    # 公开文档（bilibili-API-collect）中的示例向量
    m = bilibili.mixin_key("7cd084941338484aae1ad9425b84077c", "4932caff0ff746eab6f01bf08b70ac45")
    assert m == "ea1db124af3c7062474693fa704f4ff8"
    p = bilibili.wbi_sign({"foo": "114", "bar": "514", "zab": 1919810}, m, wts=1702204169)
    assert p["w_rid"] == "8f6f2b5b3d485fe1886cec6a0be8c5d4" and p["wts"] == "1702204169"


def test_wbi_sign_strips_reserved_chars():
    p = bilibili.wbi_sign({"keyword": "a!b'c(d)e*"}, "x" * 32, wts=1)
    assert p["keyword"] == "abcde"


def test_wbi_keys_from_nav_unlogged():
    nav = {"code": -101, "data": {"wbi_img": {"img_url": "https://i0.hdslb.com/bfs/wbi/abc123.png",
                                              "sub_url": "https://i0.hdslb.com/bfs/wbi/def456.png"}}}
    assert bilibili.wbi_keys_from_nav(nav) == ("abc123", "def456")
    with pytest.raises(RuntimeError):
        bilibili.wbi_keys_from_nav({"code": -101, "data": {}})


def test_parse_length_and_risk_detection():
    assert bilibili.parse_length("00:45") == 45
    assert bilibili.parse_length("1:02:03") == 3723
    assert bilibili.parse_length(30) == 30 and bilibili.parse_length("x") == 0
    assert bilibili.is_risk_error(bilibili.BiliApiError("x", -352))
    assert bilibili.is_risk_error(HttpError("412", 412))
    assert not bilibili.is_risk_error(HttpError("403", 403))
    assert not bilibili.is_risk_error(bilibili.BiliApiError("x", -404))


# ------------------------------------------------------------ UP 主投稿解析
def test_parse_up_items_filters_duration_age_ratio(now, cfg):
    items = bilibili.normalize_space_series(samples.bilibili_space_series(now))
    up = {"mid": 2001, "name": "样例手工UP", "tags": ["手工"]}
    out = bilibili.parse_up_items(items, up, 50_000, cfg, now)
    assert [c["id"] for c in out] == ["bilibili_BV1upsmpl01", "bilibili_BV1upsmpl05"]
    c = out[0]
    assert c["route"] == "cn_to_overseas" and c["author"] == "样例手工UP"
    assert c["metrics"]["followers"] == 50_000 and abs(c["metrics"]["ratio"] - 8.0) < 1e-6
    assert c["ratio_basis"] == "followers" and "UP主" in c["tags"] and "手工" in c["tags"]
    assert c["thumbnail"].startswith("https://")


def test_parse_up_items_unknown_followers_not_ratio_filtered(now, cfg):
    items = bilibili.normalize_space_series(samples.bilibili_space_series(now))
    out = bilibili.parse_up_items(items, {"mid": 1, "name": "x"}, 0, cfg, now)
    assert "bilibili_BV1upsmpl03" in [c["id"] for c in out]       # 粉丝未知时不按比值过滤


def test_normalize_space_wbi(now):
    items = bilibili.normalize_space_wbi(samples.bilibili_space_wbi(now))
    assert items[0]["duration"] == 45 and items[0]["view"] == 300_000 and items[1]["duration"] == 3665


# ------------------------------------------------------------ 假 http
class FakeBili:
    """按 URL 路由的假 http；wbi 投稿接口返回 412，模拟风控。"""

    def __init__(self, now, wbi_status=412, series_fail=0):
        self.now, self.calls, self.wbi_status, self.series_fail = now, [], wbi_status, series_fail

    def get(self, url, params=None, headers=None):
        self.calls.append(url)
        return None

    def get_json(self, url, params=None, headers=None):
        self.calls.append(url)
        n = self.now
        if url == bilibili.NAV_URL:
            return {"code": -101, "data": {"wbi_img": {"img_url": "https://x/wbi/aaaa.png",
                                                       "sub_url": "https://x/wbi/bbbb.png"}}}
        if url == bilibili.POPULAR_URL:
            return samples.bilibili_payloads(n)["热门"] if params["pn"] == 1 else \
                {"code": 0, "data": {"list": [], "no_more": True}}
        if url == bilibili.RANKING_URL:
            return samples.bilibili_payloads(n)["动物圈"]
        if url == bilibili.WEEKLY_LIST_URL:
            return {"code": 0, "data": {"list": [{"number": 403}]}}
        if url == bilibili.WEEKLY_ONE_URL:
            assert "w_rid" in params and "wts" in params
            return {"code": -352, "message": "-352"}
        if url == bilibili.PRECIOUS_URL:
            return samples.bilibili_precious(n)
        if url == bilibili.SEARCH_WBI_URL:
            assert "w_rid" in params and "wts" in params
            return samples.bilibili_search(n)
        if url == bilibili.SPACE_WBI_URL:
            if self.wbi_status == 200:
                return samples.bilibili_space_wbi(n)
            raise HttpError(f"{url} -> HTTP {self.wbi_status}", self.wbi_status)
        if url == bilibili.SPACE_SERIES_URL:
            if self.series_fail > 0:
                self.series_fail -= 1
                raise HttpError(f"{url} -> HTTP 412", 412)
            return samples.bilibili_space_series(n)
        if url == bilibili.RELATION_URL:
            return {"code": 0, "data": {"follower": samples.BILI_FOLLOWERS.get(params["vmid"], 50_000)}}
        if url == bilibili.VIEW_URL:
            return {"code": 0, "data": {"stat": {"view": 410_000, "like": 30_000, "reply": 800}}}
        raise AssertionError(f"未预期的 URL {url}")


def _cfg_with_ups(cfg, **up):
    b = {**cfg["bilibili"], "up_masters": [{"mid": 2001, "name": "样例手工UP", "tags": ["手工"]},
                                          {"mid": 2002, "name": "样例二号"}],
         "up": {**cfg["bilibili"].get("up", {}), "risk_backoff_sec": 0, "risk_retries": 1, **up}}
    return {**cfg, "bilibili": b}


def test_up_masters_wbi_risk_falls_back_to_series(now, cfg):
    http, warns = FakeBili(now), []
    cfg = _cfg_with_ups(cfg)
    signer = bilibili.WbiSigner(http, {})
    out = bilibili.fetch_up_masters(cfg, http, now, {}, signer, warns)
    # wbi 只试一次，之后两个 UP 都走 series
    assert http.calls.count(bilibili.SPACE_WBI_URL) == 1
    assert http.calls.count(bilibili.SPACE_SERIES_URL) == 2
    assert any("降级" in w for w in warns)
    assert {c["id"] for c in out} == {"bilibili_BV1upsmpl01", "bilibili_BV1upsmpl05"} or len(out) == 4
    top = max(out, key=lambda c: c["metrics"]["views"])
    assert top["metrics"]["likes"] == 30_000          # view 接口补全了互动
    assert all(c["route"] == "cn_to_overseas" for c in out)


def test_up_masters_wbi_success(now, cfg):
    http, warns = FakeBili(now, wbi_status=200), []
    out = bilibili.fetch_up_masters(_cfg_with_ups(cfg), http, now, {}, bilibili.WbiSigner(http, {}), warns)
    assert http.calls.count(bilibili.SPACE_SERIES_URL) == 0
    assert "bilibili_BV1wbismp01" in {c["id"] for c in out} and not any("降级" in w for w in warns)


def test_up_masters_series_412_retry_then_skip(now, cfg):
    slept = []
    http, warns = FakeBili(now, series_fail=3), []
    cfg = _cfg_with_ups(cfg, space_api="series", risk_backoff_sec=5, risk_retries=1)
    out = bilibili.fetch_up_masters(cfg, http, now, {}, bilibili.WbiSigner(http, {}), warns, sleep=slept.append)
    # UP1：412 -> 等待重试 -> 412 -> 跳过；UP2：412 -> 等待重试 -> 成功
    assert slept == [5, 5] and len(out) >= 1
    assert any("2001" in w and "投稿获取失败" in w for w in warns)

    slept2 = []
    http2, warns2 = FakeBili(now, series_fail=2), []
    cfg2 = _cfg_with_ups(cfg, space_api="series", risk_backoff_sec=5, risk_retries=2)
    out2 = bilibili.fetch_up_masters(cfg2, http2, now, {}, bilibili.WbiSigner(http, {}), warns2, sleep=slept2.append)
    assert slept2 == [5, 10] and len(out2) >= 2


def test_bilibili_fetch_end_to_end_with_degrade(now, cfg):
    cfg = _cfg_with_ups(cfg)
    cfg["bilibili"]["max_age_days"] = 10 ** 6
    http, warns = FakeBili(now), []
    out = bilibili.fetch(cfg, http, now, warnings=warns, sleep=lambda s: None)
    ids = [c["id"] for c in out]
    assert len(ids) == len(set(ids))
    assert "bilibili_BV1sample001" in ids and "bilibili_BV1upsmpl01" in ids
    assert all(c["route"] == "cn_to_overseas" and "_mid" not in c for c in out)
    assert any("每周必看" in w and "-352" in w for w in warns)     # 风控优雅降级并记录
    assert http.calls[0] == bilibili.HOME_URL                       # 先预热主页拿 cookie


def test_bilibili_offline_includes_up_samples(now, cfg):
    out = bilibili.fetch_offline(cfg, now)
    assert {"bilibili_BV1upsmpl01", "bilibili_BV1upsmpl05"} <= {c["id"] for c in out}


# ------------------------------------------------------------ 代理规则
def test_http_proxy_rules():
    h = Http(proxy="", proxy_rules={"bilibili.com": "direct", "hdslb.com": "direct",
                                    "youtube.com": "http://127.0.0.1:10808"})
    assert h.proxy_mode("api.bilibili.com") == "direct"
    assert h.proxy_mode("www.youtube.com") == "http://127.0.0.1:10808"
    assert h.proxy_mode("notbilibili.com") == "system"
    assert h.proxy_mode("www.reddit.com") == "system"
    sess, proxies = h._session_and_proxies("api.bilibili.com")
    assert sess is not h.session and sess.trust_env is False and sess.cookies is h.session.cookies
    sess, proxies = h._session_and_proxies("www.youtube.com")
    assert sess is h.session and proxies == {"http": "http://127.0.0.1:10808", "https": "http://127.0.0.1:10808"}


# ------------------------------------------------------------ YouTube 赛道标签
def test_youtube_tag_channel_track_a():
    c = {"tags": ["rss", "shorts"], "route": "overseas_to_cn"}
    youtube.tag_channel(c, {"niches": ["impossible_cut"], "ai": True})
    assert c["tags"] == ["rss", "shorts", "impossible_cut", "AI", "track_a_inspiration"]
    assert c["route"] == "overseas_to_cn"
    c2 = youtube.tag_channel({"tags": []}, {"niches": ["science"]})
    assert "track_a_inspiration" not in c2["tags"]
    c3 = youtube.tag_channel({"tags": []}, {"niches": ["gravity_fluid"], "track_a": True})
    assert "track_a_inspiration" in c3["tags"] and "AI" not in c3["tags"]


def test_youtube_fetch_uses_per_channel_shorts_flag(now, cfg):
    urls = []

    class FakeYT:
        def get(self, url, params=None, headers=None):
            urls.append(url)

            class R:
                text = samples.youtube_rss(now)
            return R()

    cfg = {**cfg, "youtube": {"rss": {"channels": [
        {"id": "UCaaa", "name": "A", "niches": ["micro_asmr"], "ai": True},
        {"id": "UCbbb", "name": "B", "niches": ["science"], "shorts_only": False}]}, "api": {"api_key": ""}}}
    out = youtube.fetch(cfg, FakeYT(), now)
    assert urls[0].endswith("playlist_id=UUSHaaa") and urls[1].endswith("channel_id=UCbbb")
    a = [c for c in out if "micro_asmr" in c["tags"]]
    b = [c for c in out if "science" in c["tags"]]
    assert a and all("track_a_inspiration" in c["tags"] for c in a)
    assert b and all("track_a_inspiration" not in c["tags"] for c in b)
    assert all(c["route"] == "overseas_to_cn" for c in out)


def test_youtube_rate_limit_circuit_breaker(now, cfg):
    urls = []

    class LimitedYT:
        def get(self, url, params=None, headers=None):
            urls.append(url)
            raise HttpError(f"{url} -> HTTP 403", 403)

    chans = [{"id": f"UC{i:022d}", "name": f"Ch{i}"} for i in range(6)]
    cfg = {**cfg, "youtube": {"rss": {"channels": chans}, "api": {"api_key": ""}}}
    warns = []
    with pytest.raises(RuntimeError, match="YouTube 全部失败"):
        youtube.fetch(cfg, LimitedYT(), now, warnings=warns)
    assert len(urls) == 3  # 连续 3 次 403 后立即熔断，不再打第 4~6 个


def test_youtube_rss_403_falls_back_to_web_channel_page(now, cfg):
    sample_data = {
        "metadata": {"channelMetadataRenderer": {"title": "Fallback Channel"}},
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {
            "selected": True,
            "content": {"richGridRenderer": {"contents": [
                {"richItemRenderer": {"content": {"shortsLockupViewModel": {
                    "entityId": "shorts-shelf-item-vid001",
                    "overlayMetadata": {
                        "primaryText": {"content": "Glass Apple Cutting ASMR"},
                        "secondRow": {"metadataParts": [{"text": {"content": "1.2M views"}}]},
                    },
                }}}},
                {"richItemRenderer": {"content": {"shortsLockupViewModel": {
                    "entityId": "shorts-shelf-item-vid002",
                    "overlayMetadata": {
                        "primaryText": {"content": "Normal Cut"},
                        "secondRow": {"metadataParts": [{"text": {"content": "100K views"}}]},
                    },
                }}}},
                {"richItemRenderer": {"content": {"shortsLockupViewModel": {
                    "entityId": "shorts-shelf-item-vid003",
                    "overlayMetadata": {
                        "primaryText": {"content": "Small Cut"},
                        "secondRow": {"metadataParts": [{"text": {"content": "50K views"}}]},
                    },
                }}}},
            ]}},
        }}]}}
    }
    long_data = {
        "metadata": {"channelMetadataRenderer": {"title": "Long Channel"}},
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {
            "selected": True,
            "content": {"richGridRenderer": {"contents": [
                {"richItemRenderer": {"content": {"lockupViewModel": {
                    "contentId": "vidlong1",
                    "contentImage": {"thumbnailViewModel": {"overlays": [{"thumbnailBottomOverlayViewModel": {
                        "badges": [{"thumbnailBadgeViewModel": {"text": "0:45"}}]
                    }}]}},
                    "metadata": {"lockupMetadataViewModel": {
                        "title": {"content": "Cat Ramen 45s"},
                        "metadata": {"contentMetadataViewModel": {"metadataRows": [{"metadataParts": [
                            {"text": {"content": "250K views"}}, {"text": {"content": "5 days ago"}}
                        ]}]}},
                    }},
                }}}},
                {"richItemRenderer": {"content": {"lockupViewModel": {
                    "contentId": "vidlong2",
                    "contentImage": {"thumbnailViewModel": {"overlays": [{"thumbnailBottomOverlayViewModel": {
                        "badges": [{"thumbnailBadgeViewModel": {"text": "1:30"}}]
                    }}]}},
                    "metadata": {"lockupMetadataViewModel": {
                        "title": {"content": "Baseline"},
                        "metadata": {"contentMetadataViewModel": {"metadataRows": [{"metadataParts": [
                            {"text": {"content": "20K views"}}, {"text": {"content": "10 days ago"}}
                        ]}]}},
                    }},
                }}}},
            ]}},
        }}]}}
    }
    import json as _json

    class FallbackYT:
        def __init__(self):
            self.urls = []

        def get(self, url, params=None, headers=None):
            self.urls.append(url)
            if "feeds/videos.xml" in url:
                raise HttpError(f"{url} -> HTTP 403", 403)

            class R:
                def __init__(self, txt):
                    self.text = txt

            payload = sample_data if "/shorts" in url else long_data
            return R(f"<html><script>var ytInitialData = {_json.dumps(payload)};</script></html>")

    chans = [
        {"id": "UCaaa", "name": "A", "niches": ["impossible_cut"], "ai": True},
        {"id": "UCbbb", "name": "B", "niches": ["animal_workers"], "ai": True, "shorts_only": False},
    ]
    cfg2 = {**cfg, "youtube": {"rss": {"channels": chans}, "api": {"api_key": ""}}}
    warns, http = [], FallbackYT()
    out = youtube.fetch(cfg2, http, now, warnings=warns)
    assert any("降级为公开频道页" in w for w in warns)
    # 第一个频道触发 RSS 403 降级后，第二个频道不再试 RSS 直接走 web
    assert sum(1 for u in http.urls if "feeds/videos.xml" in u) == 1
    assert {c["id"] for c in out} == {"youtube_vid001", "youtube_vid002", "youtube_vidlong1"}
    v1 = next(c for c in out if c["id"] == "youtube_vid001")
    v2 = next(c for c in out if c["id"] == "youtube_vidlong1")
    assert v1["metrics"]["views"] == 1_200_000 and "web" in v1["tags"] and "track_a_inspiration" in v1["tags"]
    assert v2["duration_sec"] == 45 and v2["metrics"]["views"] == 250_000 and v2["published_at"]


def test_bilibili_precious_and_board_filters(now, cfg):
    cfg_f = {**cfg, "bilibili": {
        **cfg["bilibili"], "max_age_days": 1000,
        "exclude_tnames": ["宅舞"], "exclude_keywords": ["新闻"],
    }}
    items = [
        {"bvid": "BV1ok", "title": "手工微缩水车", "tname": "手工", "duration": 25,
         "pubdate": int(now.timestamp()) - 86400, "stat": {"view": 100_000, "like": 5_000}, "owner": {"mid": 1, "name": "a"}},
        {"bvid": "BV1cos", "title": "漫展跳宅舞", "tname": "宅舞", "duration": 25,
         "pubdate": int(now.timestamp()) - 86400, "stat": {"view": 100_000, "like": 5_000}, "owner": {"mid": 2, "name": "b"}},
        {"bvid": "BV1news", "title": "突发新闻回应", "tname": "日常", "duration": 25,
         "pubdate": int(now.timestamp()) - 86400, "stat": {"view": 100_000, "like": 5_000}, "owner": {"mid": 3, "name": "c"}},
    ]
    out = bilibili.parse_items(items, cfg_f, now, "热门")
    assert [c["id"] for c in out] == ["bilibili_BV1ok"]
    # 入站必刷在放宽 max_age_days 时能解析出来
    prec = bilibili.parse_items(bilibili._check(samples.bilibili_precious(now), "precious"), cfg_f, now, "入站必刷")
    assert [c["id"] for c in prec] == ["bilibili_BV1prec0001"] and "入站必刷" in prec[0]["tags"]


def test_bilibili_search_and_risk_degrade(now, cfg):
    http, warns = FakeBili(now), []
    cfg_s = {**cfg, "bilibili": {**cfg["bilibili"], "search_keywords": ["解压"], "search_min_views": 20000}}
    out = bilibili.fetch_search(cfg_s, http, now, {}, bilibili.WbiSigner(http, {}), warns)
    assert [c["id"] for c in out] == ["bilibili_BV1srch0001"]
    assert out[0]["title"] == "解压钢珠物理模拟" and out[0]["metrics"]["followers"] == 20_000
    assert out[0]["route"] == "cn_to_overseas"

    class RiskSearchHttp(FakeBili):
        def get_json(self, url, params=None, headers=None):
            if url == bilibili.SEARCH_WBI_URL:
                return {"code": -352, "message": "风控"}
            return super().get_json(url, params=params, headers=headers)

    warns2 = []
    out2 = bilibili.fetch_search(cfg_s, RiskSearchHttp(now), now, {}, bilibili.WbiSigner(http, {}), warns2)
    assert out2 == [] and any("风控" in w for w in warns2)
