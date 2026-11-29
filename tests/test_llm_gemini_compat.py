import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient

from api.index import app
from app.config import Config, LLMSettings
from app.llm import LLM, apply_gemini_compat_params


def test_gemini_compat_params_enforces_safe_defaults_and_no_none():
    flash = apply_gemini_compat_params(
        {"model": "gemini-3.5-flash-lite", "max_tokens": 500},
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-3.5-flash-lite",
    )
    assert flash["max_tokens"] == 4096
    assert flash["reasoning_effort"] == "minimal"
    assert "extra_body" not in flash

    quality = apply_gemini_compat_params(
        {"model": "gemini-4-hydrogen", "max_tokens": 4096, "reasoning_effort": "none"},
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-4-hydrogen",
    )
    assert quality["max_tokens"] == 8192
    assert quality["reasoning_effort"] == "low"

    # Non-Gemini endpoints remain completely untouched
    ds = apply_gemini_compat_params(
        {"model": "deepseek-flash", "max_tokens": 500},
        "https://api.deepseek.com",
        "deepseek-flash",
    )
    assert ds == {"model": "deepseek-flash", "max_tokens": 500}


def test_config_prefers_gemini_with_deepseek_fallback_and_preserves_legacy(monkeypatch):
    # Legacy mode: GEMINI_API_KEY unset -> 100% existing DeepSeek config
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "ds-key")
    monkeypatch.setenv("LLM_API_BASE", "https://api.deepseek.com")
    monkeypatch.setenv("LLM_MODEL", "deepseek-flash")

    cfg = Config.__new__(Config)
    cfg._initialized = False
    cfg._load_initial_config()
    assert cfg.llm["default"].model == "deepseek-flash"
    assert cfg.llm["default"].base_url == "https://api.deepseek.com"
    assert cfg.llm["default"].api_key == "ds-key"
    assert cfg.llm["default"].fallback_api_key is None

    # Paid Gemini primary + DeepSeek fallback
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    cfg2 = Config.__new__(Config)
    cfg2._initialized = False
    cfg2._load_initial_config()
    assert cfg2.llm["default"].model == "gemini-3.5-flash-lite"
    assert cfg2.llm["default"].base_url == "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert cfg2.llm["default"].api_key == "gem-key"
    assert cfg2.llm["default"].fallback_model == "deepseek-flash"
    assert cfg2.llm["default"].fallback_base_url == "https://api.deepseek.com"
    assert cfg2.llm["default"].fallback_api_key == "ds-key"


def test_llm_ask_falls_back_to_deepseek_on_truncation_or_error():
    settings = LLMSettings(
        model="gemini-3.5-flash-lite",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        api_key="gem-key",
        max_tokens=4096,
        temperature=0.5,
        api_type="",
        api_version="",
        fallback_model="deepseek-flash",
        fallback_base_url="https://api.deepseek.com",
        fallback_api_key="ds-key",
    )
    LLM._instances.pop("test_gemini_fb", None)
    llm = LLM(
        config_name="test_gemini_fb",
        llm_config={"default": settings, "test_gemini_fb": settings},
    )

    captured_primary = {}
    captured_fallback = {}

    async def fake_primary_create(**kwargs):
        captured_primary.update(kwargs)
        # Simulate Gemini thinking hitting max_tokens with empty content
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=""),
                    finish_reason="length",
                )
            ],
            usage=None,
        )

    async def fake_fallback_create(**kwargs):
        captured_fallback.update(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="fallback ok"),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )

    llm.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_primary_create))
    )
    llm.fallback_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_fallback_create))
    )

    out = asyncio.run(llm.ask(messages=[{"role": "user", "content": "hi"}], stream=False))
    assert out == "fallback ok"
    assert captured_primary["reasoning_effort"] == "minimal"
    assert captured_primary["max_tokens"] == 4096
    assert captured_fallback["model"] == "deepseek-flash"
    assert "reasoning_effort" not in captured_fallback
    LLM._instances.pop("test_gemini_fb", None)


def test_ai_chat_uses_gemini_safe_tokens_and_falls_back_to_deepseek(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "ds-key")
    monkeypatch.setenv("LLM_API_BASE", "https://api.deepseek.com")
    monkeypatch.setenv("LLM_MODEL", "deepseek-flash")

    calls = []

    class FakeClient:
        def __init__(self, api_key, base_url):
            self.api_key = api_key
            self.base_url = base_url
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._create)
            )

        async def _create(self, **kwargs):
            calls.append((self.base_url, kwargs))
            if "generativelanguage.googleapis.com" in self.base_url:
                raise RuntimeError("simulated gemini 429")
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="DeepSeek chat reply"),
                        finish_reason="stop",
                    )
                ]
            )

    monkeypatch.setattr("openai.AsyncOpenAI", FakeClient)

    response = TestClient(app).post("/api/ai_chat", json={"message": "Where should we meet?", "lang": "en"})
    assert response.status_code == 200
    res = response.json()
    assert res["success"] is True
    assert res["mode"] == "llm"
    assert res["response"] == "DeepSeek chat reply"
    assert len(calls) == 2
    assert calls[0][0] == "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert calls[0][1]["model"] == "gemini-3.5-flash-lite"
    assert calls[0][1]["max_tokens"] == 4096
    assert calls[0][1]["reasoning_effort"] == "minimal"
    assert calls[1][0] == "https://api.deepseek.com"
    assert calls[1][1]["model"] == "deepseek-flash"
    assert "reasoning_effort" not in calls[1][1]
