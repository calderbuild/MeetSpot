import asyncio

import api.index


def test_amap_config_does_not_leak_web_key(monkeypatch):
    monkeypatch.setenv("AMAP_JS_API_KEY", "")
    monkeypatch.setenv("AMAP_SECURITY_JS_CODE", "sec-code")
    monkeypatch.setattr(api.index, "AMAP_API_KEY", "web-secret")
    monkeypatch.setattr(api.index, "config", None)

    result = asyncio.run(api.index.get_amap_config())

    assert result["api_key"] == ""
    assert "web-secret" not in result.values()
    assert "security_js_code" not in result
    assert "sec-code" not in result.values()


def test_amap_config_returns_js_key_when_configured(monkeypatch):
    monkeypatch.setenv("AMAP_JS_API_KEY", "js-key")
    monkeypatch.setattr(api.index, "AMAP_API_KEY", "web-secret")
    monkeypatch.setattr(api.index, "config", None)

    result = asyncio.run(api.index.get_amap_config())

    assert result["api_key"] == "js-key"


def test_legacy_toml_browser_key_reaches_public_config(monkeypatch):
    from app.config import Config

    monkeypatch.delenv("AMAP_JS_API_KEY", raising=False)
    settings = object.__new__(Config)
    monkeypatch.setattr(Config, "_load_config", lambda self: {
        "amap": {"api_key": "server-fixture", "web_api_key": "old-browser-fixture"},
    })
    settings._load_initial_config()
    monkeypatch.setattr(api.index, "config", settings)
    assert asyncio.run(api.index.get_amap_config())["api_key"] == "old-browser-fixture"
