import json

from radar import render
from radar.cli import main
from radar.config import EXAMPLE_CONFIG
from radar.net import Http, HttpError

import pytest

CONTRACT_KEYS = {"id", "source", "url", "title", "author", "metrics", "duration_sec",
                 "published_at", "route", "score", "selected"}


def test_cli_offline_sample_end_to_end(tmp_path, capsys):
    ws = tmp_path / "ws"
    assert main(["--config", str(EXAMPLE_CONFIG), "--workspace", str(ws), "run", "--offline-sample"]) == 0
    inbox = ws / "01_inbox"
    cands = json.loads((inbox / "candidates.json").read_text(encoding="utf-8"))
    assert len(cands) >= 8
    for c in cands:
        assert CONTRACT_KEYS <= set(c)
        assert set(c["metrics"]) >= {"views", "likes", "followers", "ratio"}
        assert c["source"] in ("reddit", "youtube", "bilibili", "manual")
        assert c["route"] in ("overseas_to_cn", "cn_to_overseas", "track_a_inspiration")
    assert {c["source"] for c in cands} == {"reddit", "youtube", "bilibili", "manual"}
    assert all(c["selected"] for c in cands if c["source"] == "manual")
    assert not (inbox / "seen.json").exists()                    # 离线模式不写 seen
    html = (inbox / "radar.html").read_text(encoding="utf-8")
    assert "导出 selected JSON" in html and cands[0]["id"] in html
    # render 子命令只重绘 html
    (inbox / "radar.html").unlink()
    assert main(["--config", str(EXAMPLE_CONFIG), "--workspace", str(ws), "render"]) == 0
    assert (inbox / "radar.html").exists()


def test_cli_limit_and_sources(tmp_path):
    ws = tmp_path / "ws"
    assert main(["--config", str(EXAMPLE_CONFIG), "--workspace", str(ws), "run", "--offline-sample", "--sources", "reddit,manual", "--limit", "1"]) == 0
    cands = json.loads((ws / "01_inbox" / "candidates.json").read_text(encoding="utf-8"))
    assert [c["source"] for c in cands].count("reddit") == 1
    assert {c["source"] for c in cands} == {"reddit", "manual"}


def test_cli_render_without_candidates(tmp_path):
    assert main(["--config", str(EXAMPLE_CONFIG), "--workspace", str(tmp_path / "empty"), "render"]) == 2


def test_html_escapes_script_breakout():
    evil = [{"id": "x", "title": "</script><script>alert(1)</script>", "url": "https://e.com", "source": "reddit",
             "route": "overseas_to_cn", "metrics": {}, "score": 1, "selected": False}]
    html = render.render_html(evil)
    assert "</script><script>alert(1)" not in html
    data = html.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert json.loads(data)[0]["title"] == evil[0]["title"]


# ------------------------------------------------------------ 网络层（用假 session，不访问外网）
class _Resp:
    def __init__(self, status, payload=None, headers=None):
        self.status_code, self._p, self.headers, self.text = status, payload, headers or {}, "x"

    def json(self):
        if self._p is None:
            raise ValueError("no json")
        return self._p


class _Session:
    def __init__(self, responses):
        self.headers, self.responses, self.calls = {}, list(responses), 0

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls += 1
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _http(resps, **kw):
    return Http(user_agent="ua-test", min_interval=0, retries=3, backoff=0,
                session=_Session(resps), sleep=lambda s: None, **kw)


def test_http_retries_then_succeeds():
    h = _http([_Resp(429), _Resp(503), _Resp(200, {"ok": 1})])
    assert h.get_json("https://e.com/x") == {"ok": 1}
    assert h.session.calls == 3 and h.session.headers["User-Agent"] == "ua-test"


def test_http_no_retry_on_403_and_reports_status():
    h = _http([_Resp(403), _Resp(200, {})])
    with pytest.raises(HttpError) as ei:
        h.get("https://e.com/x")
    assert ei.value.status == 403 and h.session.calls == 1


def test_http_gives_up_after_retries():
    h = _http([_Resp(500)] * 3)
    with pytest.raises(HttpError, match="重试 3 次"):
        h.get("https://e.com/x")


def test_reddit_fetch_falls_back_to_second_host(now, cfg):
    from radar import samples
    from radar.sources import reddit

    class FakeHttp:
        def __init__(self):
            self.urls = []

        def get_json(self, url, params=None, headers=None):
            self.urls.append(url)
            if "www.reddit.com" in url:
                raise HttpError("403", 403)
            return samples.reddit_listings(now)["oddlysatisfying"]

    cfg = {**cfg, "reddit": {**cfg["reddit"], "subreddits": ["oddlysatisfying"]}}
    http = FakeHttp()
    out = reddit.fetch(cfg, http, now)
    assert len(out) == 1 and "old.reddit.com" in http.urls[1]


def test_collect_isolates_source_failure(tmp_path, now, cfg):
    from radar import pipeline

    class DeadHttp:
        def get_json(self, *a, **k):
            raise HttpError("HTTP 403 blocked", 403)

        get = get_json

    cfg = {**cfg, "youtube": {**cfg["youtube"], "rss": {**cfg["youtube"]["rss"], "channels": []}}}
    cands, report = pipeline.collect(cfg, ["reddit", "bilibili", "manual"], tmp_path, offline=False,
                                     http=DeadHttp(), now=now)
    assert report["reddit"]["status"] == "error" and "403" in report["reddit"]["error"]
    assert report["bilibili"]["status"] == "error"
    assert report["manual"]["status"] == "ok" and cands == []



def test_reddit_blocked_aborts_early(now, cfg):
    from radar.sources import reddit

    class Blocked:
        n = 0

        def get_json(self, url, params=None, headers=None):
            Blocked.n += 1
            raise HttpError("HTTP 403", 403)

    with pytest.raises(RuntimeError, match="403"):
        reddit.fetch(cfg, Blocked(), now)
    assert Blocked.n == 2          # 只试了首个板块的两个 host，就提前终止
