"""Hardening tests for Wave 2 Slice 3 (core, agent, maps, logging)."""

import asyncio
import inspect
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from loguru import logger as loguru_logger
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)
from tenacity import wait_none

from app import geography, llm as llm_module, logger as app_logger
from app.agent.meetspot_agent import MeetSpotAgent
from app.agent.tools import CalculateCenterTool, GroupTasteTool
from app.config import Config, LLMSettings
from app.exceptions import TokenLimitExceeded
from app.schema import AgentState, Function, Message, ToolCall
from app.tool import amap_client, google_maps_client, meetspot_recommender, qloo_client
from app.tool.meetspot_recommender import CafeRecommender


def _capture_logs():
    records = []
    handler_id = loguru_logger.add(
        lambda msg: records.append((msg.record["level"].name, str(msg))),
        level="DEBUG",
    )
    return handler_id, records


def _http_response(status_code: int) -> httpx.Response:
    req = httpx.Request("POST", "https://model.invalid/v1/chat/completions")
    return httpx.Response(status_code=status_code, request=req)


# ========== AP-01: log rotation & prod file level ==========


def test_ap01_logger_rotation_and_env_default_level(monkeypatch):
    calls = []

    def fake_add(sink, **kwargs):
        calls.append((sink, kwargs))
        return len(calls)

    monkeypatch.setattr(app_logger._logger, "remove", lambda: None)
    monkeypatch.setattr(app_logger._logger, "add", fake_add)

    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    app_logger.define_log_level(name="dev")
    _, dev_file_kwargs = calls[-1]
    assert dev_file_kwargs["level"] == "DEBUG"
    assert dev_file_kwargs["rotation"] == "10 MB"
    assert dev_file_kwargs["retention"] == 3
    assert dev_file_kwargs["compression"] == "zip"

    monkeypatch.setenv("RENDER", "true")
    app_logger.define_log_level(name="render")
    assert calls[-1][1]["level"] == "INFO"

    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    app_logger.define_log_level(name="railway")
    assert calls[-1][1]["level"] == "INFO"


# ========== AP-17: YOUR_* placeholders treated as unset ==========


def test_ap17_your_placeholders_treated_as_unset(monkeypatch):
    for key in (
        "GEMINI_API_KEY",
        "LLM_API_KEY",
        "OPENAI_API_KEY",
        "AMAP_API_KEY",
        "AMAP_JS_API_KEY",
        "AMAP_SECURITY_JS_CODE",
        "GOOGLE_MAPS_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = object.__new__(Config)
    monkeypatch.setattr(
        Config,
        "_load_config",
        lambda self: {
            "amap": {
                "api_key": "YOUR_AMAP_API_KEY",
                "js_api_key": "YOUR_AMAP_JS_KEY",
                "security_js_code": "YOUR_AMAP_SECURITY_JS_CODE",
            },
            "google": {"api_key": "YOUR_GOOGLE_MAPS_KEY"},
        },
    )
    settings._load_initial_config()
    assert settings.amap is None
    assert settings.google_maps is None

    monkeypatch.setenv("AMAP_API_KEY", " real-amap-key ")
    monkeypatch.setenv("LLM_API_KEY", " your_openai_key ")
    monkeypatch.setenv("GEMINI_API_KEY", "YOUR_GEMINI_KEY")
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "YOUR_GOOGLE_KEY")
    settings._load_initial_config()
    assert settings.amap is not None
    assert settings.amap.api_key == "real-amap-key"
    assert settings.amap.security_js_code == ""
    assert settings.amap.js_api_key == ""
    assert settings.google_maps is None
    assert settings.llm["default"].api_key == ""


# ========== AP-12 & AP-23: LLM retry bounds, timeouts, thread-safe singleton ==========


def test_ap12_retry_policy_only_retries_transient_errors(monkeypatch):
    monkeypatch.setattr(llm_module.LLM, "_instances", {})
    cfg = LLMSettings(
        model="gpt-4o",
        api_key="fixture",
        base_url="https://model.invalid",
        api_type="",
        api_version="",
        max_tokens=256,
        temperature=0.0,
    )
    model = llm_module.LLM(llm_config={"default": cfg})
    assert model.ask.retry.stop.max_attempt_number == 3
    assert model.ask.retry.wait.max <= 10

    req = httpx.Request("POST", "https://model.invalid/v1/chat/completions")
    transient = [
        RateLimitError("rate", response=_http_response(429), body=None),
        APIConnectionError(request=req),
        APITimeoutError(request=req),
        InternalServerError("server", response=_http_response(500), body=None),
        APIStatusError("bad gw", response=_http_response(503), body=None),
        TimeoutError("timed out"),
        ConnectionError("reset"),
    ]
    for exc in transient:
        create = AsyncMock(side_effect=exc)
        model.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        call = llm_module.LLM.ask.retry_with(wait=wait_none())
        with pytest.raises(type(exc)):
            asyncio.run(call(model, [Message.user_message("hi")], stream=False))
        assert create.await_count == 3, f"expected 3 attempts for {type(exc).__name__}"

    non_transient = [
        ValueError("bad"),
        AuthenticationError("unauth", response=_http_response(401), body=None),
        BadRequestError("bad req", response=_http_response(400), body=None),
        TokenLimitExceeded("limit"),
    ]
    for exc in non_transient:
        create = AsyncMock(side_effect=exc)
        model.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        call = llm_module.LLM.ask.retry_with(wait=wait_none())
        with pytest.raises(type(exc)):
            asyncio.run(call(model, [Message.user_message("hi")], stream=False))
        assert create.await_count == 1, f"expected 1 attempt for {type(exc).__name__}"


def test_ap12_ap23_default_timeout_and_thread_safe_singleton(monkeypatch):
    assert inspect.signature(llm_module.LLM.ask_tool).parameters["timeout"].default == 30.0
    assert hasattr(llm_module.LLM, "_instances_lock")

    monkeypatch.setattr(llm_module.LLM, "_instances", {})
    init_calls = []

    def fake_openai(**kwargs):
        time.sleep(0.02)
        init_calls.append(kwargs)
        return SimpleNamespace(**kwargs)

    monkeypatch.setattr(llm_module, "AsyncOpenAI", fake_openai)
    cfg = LLMSettings(
        model="gpt-4o",
        api_key="fixture",
        base_url="https://model.invalid",
        api_type="",
        api_version="",
        fallback_model="fb-model",
        fallback_base_url="https://fb.invalid",
        fallback_api_key="fb-key",
    )
    results = []

    def worker():
        results.append(llm_module.LLM("shared-thread-test", llm_config={"default": cfg}))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len({id(r) for r in results}) == 1
    assert len(init_calls) == 2  # primary + fallback, initialized once
    assert all(call["timeout"] == 30.0 for call in init_calls)


# ========== S-09: agent tool-call caps ==========


def _make_call(idx: int, name: str = "geocode", args: str = '{"address": "A"}') -> ToolCall:
    return ToolCall(id=f"c{idx}", function=Function(name=name, arguments=args))


def test_s09_agent_caps_per_step_and_total_tool_calls():
    from app.agent.meetspot_agent import MAX_TOOL_CALLS_PER_STEP, MAX_TOTAL_TOOL_CALLS

    assert MAX_TOOL_CALLS_PER_STEP == 5
    calls = [_make_call(i) for i in range(8)]
    mock_llm = MagicMock(spec=llm_module.LLM)
    mock_llm.ask_tool = AsyncMock(return_value=Message(role="assistant", tool_calls=calls))
    agent = MeetSpotAgent(llm=mock_llm, language="en", map_provider="google")

    assert asyncio.run(agent.think()) is True
    assert len(agent.tool_calls) == MAX_TOOL_CALLS_PER_STEP
    assert len(agent.memory.messages[-1].tool_calls) == MAX_TOOL_CALLS_PER_STEP

    exec_mock = AsyncMock(return_value=SimpleNamespace(output="{}", error=None))
    agent.available_tools.execute = exec_mock
    agent.tool_calls = [_make_call(i) for i in range(8)]
    asyncio.run(agent.act())
    assert exec_mock.await_count == MAX_TOOL_CALLS_PER_STEP
    assert agent.total_tool_calls == MAX_TOOL_CALLS_PER_STEP

    # Exhaust budget
    agent.total_tool_calls = MAX_TOTAL_TOOL_CALLS - 1
    agent.tool_calls = [_make_call(10), _make_call(11)]
    exec_mock.reset_mock()
    asyncio.run(agent.act())
    assert exec_mock.await_count == 1
    assert agent.state == AgentState.FINISHED
    assert agent.tool_trace[-1]["ok"] is False

    # recommend() resets total_tool_calls
    agent.llm.ask_tool = AsyncMock(return_value=Message.assistant_message("Done."))
    asyncio.run(agent.recommend(["East", "West"], language="en"))
    assert agent.total_tool_calls == 0


# ========== S-26: GroupTasteTool participants cap ==========


def test_s26_group_taste_tool_caps_participants(monkeypatch):
    seen = {}

    async def fake_resolve(names, tastes):
        seen["names"] = names
        seen["tastes"] = tastes
        return None

    monkeypatch.setattr(qloo_client, "resolve_people", fake_resolve)
    tool = GroupTasteTool()
    participants = [{"name": f"P{i}", "tastes": "tea"} for i in range(15)]
    asyncio.run(tool.execute(center={"lng": 0, "lat": 0}, participants=participants))
    assert len(seen["names"]) == 10
    assert len(seen["tastes"]) == 10
    assert seen["names"][0] == "P0" and seen["names"][-1] == "P9"


# ========== S-11: _search_by_keywords dedupe and cap ==========


def test_s11_search_by_keywords_dedupes_and_caps(monkeypatch):
    rec = CafeRecommender(api_key="fixture")
    seen_terms = []

    async def fake_search(self, location, keywords, radius=2000, types="", offset=20):
        seen_terms.append(keywords)
        return [{"name": f"{keywords}-spot", "location": f"1,{len(seen_terms)}"}]

    monkeypatch.setattr(CafeRecommender, "search_pois", fake_search)
    results = asyncio.run(
        rec._search_by_keywords(
            "0,0", ["coffee", "cafe", "coffee", "   ", "bar", "bakery", "bistro"]
        )
    )
    assert seen_terms == ["coffee", "cafe", "bar"]
    assert len(results) == 3


# ========== AP-09: English transit keywords for Google provider ==========


def test_ap09_evaluate_center_uses_provider_transit_keywords(monkeypatch):
    for provider, expected in (
        ("google", ["cafe", "subway station", "bus stop"]),
        ("amap", ["咖啡馆", "地铁站", "公交站"]),
    ):
        rec = CafeRecommender(api_key="fixture", map_provider=provider)
        seen = []

        async def fake_search(self, location, keywords, radius=2000, types="", offset=20):
            seen.append(keywords)
            return []

        monkeypatch.setattr(CafeRecommender, "search_pois", fake_search)
        kw = "cafe" if provider == "google" else "咖啡馆"
        asyncio.run(rec._evaluate_center_candidate((0.0, 0.0), [(0.0, 0.0)], kw))
        assert seen == expected


# ========== AP-10: cancel dangling heat_task in finally ==========


def test_ap10_heat_task_cancelled_when_smart_center_raises(monkeypatch):
    cancelled = False
    started = asyncio.Event()

    async def fake_heat(center, people):
        nonlocal cancelled
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled = True
            raise

    async def fake_smart_center(self, *args, **kwargs):
        await started.wait()
        raise RuntimeError("boom-secret-detail")

    rec = CafeRecommender(api_key="fixture", google_api_key="gkey")
    monkeypatch.setattr(
        CafeRecommender,
        "_resolve_locations",
        AsyncMock(
            return_value=(
                [
                    {"name": "A", "lng": 0.0, "lat": 0.0, "formatted_address": "A"},
                    {"name": "B", "lng": 1.0, "lat": 0.0, "formatted_address": "B"},
                ],
                [],
            )
        ),
    )
    monkeypatch.setattr(
        CafeRecommender,
        "_resolve_group_tastes",
        AsyncMock(return_value=[{"name": "P1", "items": [{"entity_id": "1"}]}]),
    )
    monkeypatch.setattr(meetspot_recommender, "qloo_group_heat", fake_heat)
    monkeypatch.setattr(CafeRecommender, "calculate_smart_center", fake_smart_center)

    result = asyncio.run(
        rec.execute(
            ["A", "B"],
            keywords="cafe",
            language="en",
            commute_budgets=[20, 20],
            tastes=["music", "film"],
        )
    )
    assert cancelled is True
    assert "boom-secret-detail" not in result.output


# ========== AP-11: safe data.get("status") & debug log on POI geocode error ==========


def test_ap11_missing_status_and_poi_geocode_debug_log(monkeypatch):
    rec = CafeRecommender(api_key="fixture")
    monkeypatch.setattr(
        amap_client, "get_json", AsyncMock(return_value=(200, {}))
    )
    assert asyncio.run(rec.geocode("Test Place")) is None
    assert asyncio.run(rec.search_pois("0,0", "cafe")) == []

    handler_id, records = _capture_logs()
    try:
        monkeypatch.setattr(
            amap_client, "get_json", AsyncMock(side_effect=RuntimeError("boom"))
        )
        assert asyncio.run(rec._geocode_via_poi("Test Place")) is None
    finally:
        loguru_logger.remove(handler_id)
    assert any(level == "DEBUG" and "RuntimeError" in msg for level, msg in records)


# ========== AP-20: bounded concurrent center evaluation ==========


def test_ap20_calculate_smart_center_bounds_concurrency(monkeypatch):
    rec = CafeRecommender(api_key="fixture", map_provider="google")
    active = 0
    peak = 0

    async def fake_eval(self, candidate, participant_coords, keywords):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return 50.0, {"scores": {"poi_density": 50.0}}

    monkeypatch.setattr(CafeRecommender, "_evaluate_center_candidate", fake_eval)
    asyncio.run(rec.calculate_smart_center([(0.0, 0.0), (1.0, 0.0)], keywords="cafe"))
    assert 2 <= peak <= 3


# ========== AP-21: dynamic QLOO_API_BASE & Semaphore(5) ==========


def test_ap21_qloo_resolve_base_and_concurrency(monkeypatch):
    monkeypatch.setenv("QLOO_API_BASE", "https://override.example/")
    assert qloo_client._resolve_base() == "https://override.example"

    active = 0
    peak = 0
    seen_urls = []

    class Resp:
        status = 200

        async def __aenter__(self):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            return self

        async def __aexit__(self, *exc):
            nonlocal active
            active -= 1
            return False

        async def json(self):
            return {"ok": True}

    class Session:
        def get(self, url, **kwargs):
            seen_urls.append(url)
            return Resp()

    async def run_all():
        return await asyncio.gather(
            *(qloo_client._get(Session(), "/search", {}, "k") for _ in range(12))
        )

    results = asyncio.run(run_all())
    assert len(results) == 12
    assert 2 <= peak <= 5
    assert all(u == "https://override.example/search" for u in seen_urls)


# ========== AP-16: safe numeric casts in to_poi & index-keyed pct ==========


def test_ap16_to_poi_safe_casts_and_duplicate_participant_names(monkeypatch):
    for bad_rating, bad_price in [
        ("N/A", "bad"),
        (float("nan"), float("inf")),
        (True, True),
        ("", -1),
        (None, 0),
    ]:
        poi = qloo_client.to_poi(
            {
                "entity_id": "E1",
                "name": "Place",
                "location": {"lon": 0, "lat": 0},
                "properties": {
                    "business_rating": bad_rating,
                    "price_level": bad_price,
                },
            }
        )
        assert poi["biz_ext"] == {"rating": "", "cost": ""}

    poi_ok = qloo_client.to_poi(
        {
            "entity_id": "E2",
            "name": "Bistro",
            "location": {"lon": 0, "lat": 0},
            "properties": {"business_rating": "4.3", "price_level": "2"},
        }
    )
    assert poi_ok["biz_ext"] == {"rating": "4.3", "cost": "$$"}

    # Duplicate participant names must not overwrite each other in pct
    async def fake_get(session, path, params, api_key):
        if path == "/v2/analysis/compare":
            return {"results": {"tags": []}}
        if "filter.results.entities" in params:
            sig = params["signal.interests.entities"]
            scores = {"A": 0.9, "B": 0.1} if sig == "T1" else {"A": 0.1, "B": 0.9}
            return {
                "results": {
                    "entities": [
                        {"entity_id": cid, "query": {"affinity": val}}
                        for cid, val in scores.items()
                    ]
                }
            }
        return {
            "results": {
                "entities": [
                    {"entity_id": "A", "name": "Spot A", "location": {"lon": 0, "lat": 0}},
                    {"entity_id": "B", "name": "Spot B", "location": {"lon": 0, "lat": 0}},
                ]
            }
        }

    monkeypatch.setattr(qloo_client, "_get", fake_get)
    people = [
        {"name": "Alex", "items": [{"entity_id": "T1", "name": "Item1"}], "unresolved": []},
        {"name": "Alex", "items": [{"entity_id": "T2", "name": "Item2"}], "unresolved": []},
    ]
    res = asyncio.run(qloo_client.rank_venues((0, 0), "cafe", people, api_key="k"))
    assert len(res["ranked"][0]["_taste"]["people"]) == 2
    assert res["ranked"][0]["_taste"]["fair_pct"] == 0.0


# ========== AP-25: 3D unit-vector centroid & Haversine ==========


def test_ap25_spherical_centroid_and_haversine():
    center = geography.geographic_center([(179.0, 0.0), (-179.0, 0.0), (179.5, 0.5)])
    assert abs(center[0]) > 178.0
    assert -1.0 < center[1] < 1.0

    # Antipodal degenerate case does not raise
    anti = geography.geographic_center(
        [(0.0, 0.0), (180.0, 0.0), (90.0, 0.0), (-90.0, 0.0)]
    )
    assert len(anti) == 2

    equator_deg = geography.distance_meters((0.0, 0.0), (1.0, 0.0))
    lat60_deg = geography.distance_meters((0.0, 60.0), (1.0, 60.0))
    dateline_deg = geography.distance_meters((179.5, 0.0), (-179.5, 0.0))
    assert abs(equator_deg - 111195) < 500
    assert abs(lat60_deg - 55597) < 500
    assert abs(dateline_deg - 111195) < 500


# ========== S-15: Google photo URL omits server key ==========


def test_s15_google_photo_url_omits_server_key(monkeypatch):
    api_key = "SUPER_SECRET_SERVER_KEY_XYZ"
    ref = "places/sample/photos/front"

    factory = MagicMock()
    session = MagicMock(spec=google_maps_client.aiohttp.ClientSession)
    factory.return_value.__aenter__.return_value = session
    resp = session.post.return_value.__aenter__.return_value
    resp.status = 200
    resp.json = AsyncMock(
        return_value={
            "places": [
                {
                    "displayName": {"text": "Cafe"},
                    "location": {"latitude": 0.0, "longitude": 0.0},
                    "photos": [{"name": ref}],
                }
            ]
        }
    )
    monkeypatch.setattr(google_maps_client.aiohttp, "ClientSession", factory)

    pois = asyncio.run(
        google_maps_client.google_search_pois("0,0", "cafe", api_key=api_key)
    )
    photo = pois[0]["photos"][0]
    assert photo["photo_name"] == ref
    assert "key=" not in photo["url"]
    assert api_key not in photo["url"]


# ========== S-19: generic error messages in recommender ==========


@pytest.mark.parametrize(
    "exc",
    [
        amap_client.AMapRequestError("LEAK_AMAP_TOKEN_123"),
        RuntimeError("LEAK_INTERNAL_SECRET_456"),
    ],
)
def test_s19_recommender_returns_generic_error_message(monkeypatch, exc):
    rec = CafeRecommender(api_key="fixture")
    monkeypatch.setattr(CafeRecommender, "_resolve_locations", AsyncMock(side_effect=exc))
    result = asyncio.run(rec.execute(["A", "B"]))
    assert "LEAK_AMAP_TOKEN_123" not in result.output
    assert "LEAK_INTERNAL_SECRET_456" not in result.output
    assert "推荐失败" in result.output


# ========== S-20 / AP-15: no raw PII, coords, or args in logs ==========


def test_s20_ap15_logs_omit_raw_addresses_coords_args_and_content(monkeypatch):
    handler_id, records = _capture_logs()
    try:
        # MeetSpotAgent think + act
        mock_llm = MagicMock(spec=llm_module.LLM)
        mock_llm.ask_tool = AsyncMock(
            return_value=Message(
                role="assistant",
                content="SECRET_CONTENT_123",
                tool_calls=[
                    _make_call(0, "geocode", '{"address": "SECRET_ADDR_456"}')
                ],
            )
        )
        agent = MeetSpotAgent(llm=mock_llm, language="en", map_provider="google")
        agent.available_tools.execute = AsyncMock(
            return_value=SimpleNamespace(output="{}", error=None)
        )
        asyncio.run(agent.think())
        asyncio.run(agent.act())

        # CalculateCenterTool
        center_tool = CalculateCenterTool(map_provider="google")
        with monkeypatch.context() as m:
            m.setattr(
                CafeRecommender,
                "calculate_smart_center",
                AsyncMock(return_value=((116.4321, 39.8765), {"geo_center": (0, 0), "best_score": 80})),
            )
            asyncio.run(
                center_tool.execute(
                    coordinates=[{"lng": 116.4321, "lat": 39.8765}, {"lng": 116.5, "lat": 39.9}],
                    use_smart_algorithm=True,
                )
            )

        # CafeRecommender geocode + calculate_smart_center
        rec = CafeRecommender(api_key="fixture")
        monkeypatch.setattr(
            amap_client, "get_json", AsyncMock(return_value=(500, {}))
        )
        monkeypatch.setattr(CafeRecommender, "_geocode_via_poi", AsyncMock(return_value=None))
        asyncio.run(rec.geocode("SECRET_HOME_789"))
        monkeypatch.setattr(
            CafeRecommender, "_evaluate_center_candidate", AsyncMock(return_value=(50.0, {}))
        )
        asyncio.run(rec.calculate_smart_center([(116.4321, 39.8765), (116.5321, 39.9765)]))

        # Google Maps client
        factory = MagicMock()
        session = MagicMock(spec=google_maps_client.aiohttp.ClientSession)
        factory.return_value.__aenter__.return_value = session
        resp = session.get.return_value.__aenter__.return_value
        resp.status = 500
        resp.json = AsyncMock(return_value={"status": "ZERO_RESULTS"})
        monkeypatch.setattr(google_maps_client.aiohttp, "ClientSession", factory)
        asyncio.run(google_maps_client.google_geocode("SECRET_STREET_000", api_key="k"))
        resp.status = 200
        asyncio.run(google_maps_client.google_geocode("SECRET_STREET_000", api_key="k"))
        session.get.side_effect = RuntimeError("SECRET_STREET_000")
        asyncio.run(google_maps_client.google_geocode("SECRET_STREET_000", api_key="k"))
        asyncio.run(google_maps_client.google_search_pois("12.3456;78.9012", "cafe", api_key="k"))
        asyncio.run(google_maps_client.google_search_pois("12.3456,bad", "cafe", api_key="k"))
    finally:
        loguru_logger.remove(handler_id)

    joined = "\n".join(msg for _, msg in records)
    for secret in (
        "SECRET_CONTENT_123",
        "SECRET_ADDR_456",
        "SECRET_HOME_789",
        "SECRET_STREET_000",
        "116.4321",
        "39.8765",
        "12.3456;78.9012",
        "12.3456,bad",
    ):
        assert secret not in joined, f"unexpected secret leaked in logs: {secret}"
