"""YouTube 适配器：body 构造、错误翻译、token 处理（不联网）。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from publish.adapters import youtube as yt
from publish.adapters.base import AuthError, PublishError, QuotaError
from publish.models import build_context, load_job
from publish.tests.helpers import make_job


def _ctx(ws, cfg, ai=True, publish_at="2026-12-20T12:00:00-05:00", job_id="job1", **meta):
    d = make_job(ws["ready"], job_id, [{"platform": "youtube", "account": "main", "lang": "en",
                                        "publish_at": publish_at}], ai=ai, **meta)
    return build_context(load_job(d), 0, cfg)


def test_body_scheduled_shorts(ws, cfg):
    body = yt.build_body(_ctx(ws, cfg), cfg)
    sn, st = body["snippet"], body["status"]
    assert sn["title"].endswith("#Shorts") and len(sn["title"]) <= 100
    assert sn["categoryId"] == "24" and sn["defaultLanguage"] == "en"
    assert "#Shorts" in sn["description"] and "#ai" in sn["description"]
    assert st["privacyStatus"] == "private"                       # 官方定时：private + publishAt
    assert st["publishAt"] == "2026-12-20T17:00:00.000Z"          # -05:00 -> UTC
    assert st["selfDeclaredMadeForKids"] is False
    assert st["containsSyntheticMedia"] is True


def test_body_immediate_and_not_ai(ws, cfg):
    body = yt.build_body(_ctx(ws, cfg, ai=False, publish_at=None), cfg)
    assert "publishAt" not in body["status"]
    assert body["status"]["privacyStatus"] == cfg["youtube"]["immediate_privacy"] == "private"
    assert body["status"]["containsSyntheticMedia"] is False
    assert "containsSyntheticMedia" not in yt.build_body(_ctx(ws, cfg, job_id="job2"), cfg, include_synthetic=False)["status"]


def test_title_rules():
    assert yt.ensure_shorts_title("Hello") == "Hello #Shorts"
    assert yt.ensure_shorts_title("Hello #shorts") == "Hello #shorts"          # 已有则不重复
    long = yt.ensure_shorts_title("x" * 300)
    assert len(long) == 100 and long.endswith(" #Shorts")


def test_tags_and_description_limits():
    tags = yt.clean_tags(["#a", "a b", "", "x" * 150] + [f"tag{i:03d}" * 3 for i in range(200)])
    assert tags[0] == "a" and tags[1] == "a b" and len(tags[2]) == 100
    assert sum(len(t) + 1 for t in tags) <= 500
    assert len(tags) < 100                                        # 总长限制生效，没有全收
    desc = yt.build_description("é" * 6000, ["ai"])
    assert len(desc.encode("utf-8")) <= 5000


def _http_error(status, reason, message="boom"):
    from googleapiclient.errors import HttpError
    from httplib2 import Response

    content = json.dumps({"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}).encode()
    return HttpError(Response({"status": str(status)}), content)


@pytest.mark.parametrize("reason", ["quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"])
def test_quota_errors_are_translated(reason):
    err = yt.translate_http_error(_http_error(403, reason))
    assert isinstance(err, QuotaError) and err.error_type == "quota"
    assert "10,000" in str(err) and "太平洋" in str(err)


def test_upload_limit_auth_and_generic_errors():
    assert isinstance(yt.translate_http_error(_http_error(400, "uploadLimitExceeded")), QuotaError)
    a = yt.translate_http_error(_http_error(401, "authError"))
    assert isinstance(a, AuthError) and "auth" in str(a)
    g = yt.translate_http_error(_http_error(400, "invalidPublishAt", "bad time"))
    assert type(g) is PublishError and "bad time" in str(g)
    assert "youtubeSignupRequired" in str(yt.translate_http_error(_http_error(403, "youtubeSignupRequired")))


def test_missing_token_gives_actionable_auth_error(tmp_path, monkeypatch):
    monkeypatch.setattr(yt, "YT_COOKIE_DIR", tmp_path)
    with pytest.raises(AuthError) as ei:
        yt.load_credentials("main")
    assert "python -m publish auth youtube --account main" in str(ei.value)


def test_corrupt_token_gives_auth_error(tmp_path, monkeypatch):
    monkeypatch.setattr(yt, "YT_COOKIE_DIR", tmp_path)
    (tmp_path / "token_main.json").write_text("{}", encoding="utf-8")
    with pytest.raises(AuthError):
        yt.load_credentials("main")


def test_revoked_refresh_token_is_reported(tmp_path, monkeypatch):
    """token 已过期且刷新失败（invalid_grant）-> AuthError，提示重新授权。"""
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials

    monkeypatch.setattr(yt, "YT_COOKIE_DIR", tmp_path)
    creds = Credentials(token="old", refresh_token="r", token_uri="https://oauth2.googleapis.com/token",
                        client_id="cid", client_secret="sec", scopes=yt.SCOPES,
                        expiry=datetime(2020, 1, 1))
    (tmp_path / "token_main.json").write_text(creds.to_json(), encoding="utf-8")

    def fake_refresh(self, request):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    with pytest.raises(AuthError) as ei:
        yt.load_credentials("main")
    assert "invalid_grant" in str(ei.value) and "7 天" in str(ei.value)


def test_client_secret_lookup_order(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(yt, "YT_COOKIE_DIR", tmp_path)
    assert yt.client_secret_path("a", cfg) is None
    (tmp_path / "client_secret.json").write_text("{}", encoding="utf-8")
    assert yt.client_secret_path("a", cfg).name == "client_secret.json"
    (tmp_path / "client_secret_a.json").write_text("{}", encoding="utf-8")
    assert yt.client_secret_path("a", cfg).name == "client_secret_a.json"
    assert yt.client_secret_path("b", cfg).name == "client_secret.json"


def test_authorize_without_client_secret_explains_how(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(yt, "YT_COOKIE_DIR", tmp_path)
    with pytest.raises(AuthError) as ei:
        yt.authorize("main", cfg)
    assert "client_secret.json" in str(ei.value) and "Google Cloud Console" in str(ei.value)
