import asyncio

import api.index
from api import quota
from api.recommendations import MeetSpotRequest


def test_quota_disabled_when_limit_zero(monkeypatch):
    monkeypatch.setattr(quota, "FREE_DAILY_LIMIT", 0)

    async def fake_process(request, start_time, lang):
        return {"success": True, "mode": "rule"}

    monkeypatch.setattr(api.index, "_process_meetspot_request", fake_process)

    result = asyncio.run(
        api.index._find_meetspot_core(
            MeetSpotRequest(locations=["地点甲", "地点乙"]),
            raw_request=None,
        )
    )

    assert result["success"] is True
    assert "need_payment" not in result


def test_quota_exceeded_blocks_request(monkeypatch):
    monkeypatch.setattr(quota, "FREE_DAILY_LIMIT", 1)
    monkeypatch.setattr(quota, "client_ip", lambda raw_request: "1.2.3.4")

    class _URL:
        path = "/"

    class FakeRawRequest:
        url = _URL()
        cookies = {}
        headers = {}

    class FakeAsyncSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def fake_get_free_usage_today(db, ip_address):
        return 1

    async def fake_process(request, start_time, lang):
        return {"success": True, "mode": "rule"}

    monkeypatch.setattr(
        "app.db.database.AsyncSessionLocal", FakeAsyncSession
    )
    monkeypatch.setattr(
        "app.db.payment_crud.get_free_usage_today", fake_get_free_usage_today
    )
    monkeypatch.setattr(api.index, "_process_meetspot_request", fake_process)

    result = asyncio.run(
        api.index._find_meetspot_core(
            MeetSpotRequest(locations=["地点甲", "地点乙"]),
            raw_request=FakeRawRequest(),
        )
    )

    assert result["success"] is False
    assert result["need_payment"] is True
    assert result["free_used"] == 1


def _make_ip_request(headers=None, client_host="10.0.0.1"):
    class _Client:
        host = client_host

    class _Req:
        pass

    req = _Req()
    req.headers = headers or {}
    req.client = _Client() if client_host is not None else None
    return req


def test_client_ip_ignores_xff_by_default_and_even_under_render(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)

    spoofed = _make_ip_request({"x-forwarded-for": "3.3.3.3"})
    assert quota.client_ip(spoofed) == "10.0.0.1"

    monkeypatch.setenv("RENDER", "true")
    assert quota.client_ip(spoofed) == "10.0.0.1"


def test_client_ip_ignores_spoofed_leftmost_xff_when_hops_configured(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")

    req = _make_ip_request({"x-forwarded-for": "1.1.1.1, 203.0.113.10"})
    assert quota.client_ip(req) == "203.0.113.10"

    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    req_two_hops = _make_ip_request(
        {"x-forwarded-for": "1.1.1.1, 198.51.100.7, 172.70.0.1"}
    )
    assert quota.client_ip(req_two_hops) == "198.51.100.7"

    req_bad = _make_ip_request({"x-forwarded-for": "1.1.1.1, not-an-ip, 172.70.0.1"})
    assert quota.client_ip(req_bad) == "10.0.0.1"


def test_client_ip_uses_validated_cf_connecting_ip_behind_render(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)

    # Outside prod platform, neither cf-connecting-ip nor unconfigured XFF overrides peer.
    req = _make_ip_request(
        {"cf-connecting-ip": "203.0.113.9", "x-forwarded-for": "198.51.100.2"}
    )
    assert quota.client_ip(req) == "10.0.0.1"

    monkeypatch.setenv("RENDER", "true")
    assert quota.client_ip(req) == "203.0.113.9"

    req_v6 = _make_ip_request({"cf-connecting-ip": "2001:db8::1"})
    assert quota.client_ip(req_v6) == "2001:db8::1"

    req_malformed = _make_ip_request(
        {"cf-connecting-ip": "999.999.999.999", "x-forwarded-for": "198.51.100.5"}
    )
    assert quota.client_ip(req_malformed) == "10.0.0.1"

    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    assert quota.client_ip(req_malformed) == "198.51.100.5"


def test_client_ip_falls_back_on_missing_or_insufficient_hops(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")

    req_short = _make_ip_request({"x-forwarded-for": "203.0.113.4"})
    assert quota.client_ip(req_short) == "10.0.0.1"

    req_none = _make_ip_request({}, client_host=None)
    assert quota.client_ip(req_none) == "unknown"
