import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from app.agent.meetspot_agent import MeetSpotAgent
from app.agent.tools import GeocodeTool, SearchPOITool
from app.llm import LLM
from app.schema import AgentState, Function, Message, ToolCall
from app.tool import meetspot_recommender as engine


def _request(tool, arguments, call_id):
    return ToolCall(id=call_id, function=Function(name=tool, arguments=json.dumps(arguments)))


def _agent_with_model(ask_tool):
    model = Mock(spec=LLM)
    model.ask_tool = AsyncMock(side_effect=ask_tool)
    return MeetSpotAgent(llm=model, language="en", map_provider="google")


def test_react_passes_real_tool_results_to_the_next_step_and_resets_between_requests(monkeypatch):
    import app.config as settings

    monkeypatch.setattr(settings, "config", SimpleNamespace(google_maps=SimpleNamespace(api_key="fixture")))
    geocodes = {"East": "0,0", "West": "2,0"}

    async def lookup(address, *, api_key):
        return {"location": geocodes[address], "formatted_address": address + " Station"}

    search = AsyncMock(return_value=[{
        "name": "Midpoint Cafe", "location": "1,0", "address": "Midway", "biz_ext": {"rating": "4.7"},
    }])
    monkeypatch.setattr(engine, "_google_geocode", lookup)
    monkeypatch.setattr(engine, "_google_search_pois", search)

    async def next_step(messages, tools, **kwargs):
        observations = {m.tool_call_id: json.loads(m.content) for m in messages if m.role == "tool"}
        if not observations:
            assert {t["function"]["name"] for t in tools} >= {"geocode", "calculate_center", "search_poi"}
            return Message(role="assistant", tool_calls=[
                _request("geocode", {"address": name}, name) for name in geocodes
            ])
        if "center" not in observations:
            call = _request("calculate_center", {
                "coordinates": list(observations.values()), "use_smart_algorithm": False,
            }, "center")
        elif "search" not in observations:
            center = observations["center"]["center"]
            call = _request("search_poi", {
                "center_lng": center["lng"], "center_lat": center["lat"], "keywords": "cafe",
            }, "search")
        elif "rank" not in observations:
            call = _request("generate_recommendation", {
                "places": observations["search"]["places"], "center": observations["center"]["center"],
            }, "rank")
        else:
            best = observations["rank"]["recommendations"][0]
            return Message.assistant_message(f"Meet at {best['name']} near {best['address']}.")
        return Message(role="assistant", tool_calls=[call])

    agent = _agent_with_model(next_step)
    result = asyncio.run(agent.recommend(["East", "West"], keywords="cafe", language="en"))
    assert result["recommendation"] == "Meet at Midpoint Cafe near Midway."
    assert result["success"] and result["steps_executed"] == 5
    assert result["center_point"] == {"lng": 1.0, "lat": 0.0}
    assert [p["address"] for p in result["geocode_results"]] == ["East", "West"]
    assert result["search_results"][0]["rating"] == "4.7"
    assert result["tool_trace"] == [
        {"tool": tool, "ok": True}
        for tool in ("geocode", "geocode", "calculate_center", "search_poi", "generate_recommendation")
    ]
    assert agent.state == AgentState.IDLE
    agent.llm.ask_tool = AsyncMock(return_value=Message.assistant_message("Another meeting."))
    second = asyncio.run(agent.recommend(["North", "South"], language="en"))
    assert second["recommendation"] == "Another meeting."
    assert not second["geocode_results"] and not second["tool_trace"] and second["center_point"] is None


def test_model_can_recover_from_malformed_arguments_and_tool_failures():
    calls = [
        ToolCall(id="invalid", function=Function(name="geocode", arguments="invalid json")),
        _request("missing-tool", {}, "unknown"),
        _request("calculate_center", {"coordinates": []}, "insufficient"),
    ]

    async def next_step(messages, **kwargs):
        observations = [m for m in messages if m.role == "tool"]
        if not observations:
            return Message(role="assistant", tool_calls=calls)
        assert [m.tool_call_id for m in observations] == ["invalid", "unknown", "insufficient"]
        assert all(m.content for m in observations)
        return Message.assistant_message("Please supply two locations.")

    agent = _agent_with_model(next_step)
    result = asyncio.run(agent.recommend(["East"], language="en"))
    assert result["recommendation"] == "Please supply two locations."
    assert all(not step["ok"] for step in result["tool_trace"])
    assert not result["geocode_results"] and result["center_point"] is None


def test_map_tools_reuse_their_own_provider_and_never_another_tools_cache(monkeypatch):
    import app.config as settings

    monkeypatch.setattr(settings, "config", SimpleNamespace(
        google_maps=SimpleNamespace(api_key="google-fixture"), amap=SimpleNamespace(api_key="amap-fixture"),
    ))
    lookup = AsyncMock(return_value={"location": "4,5"})
    monkeypatch.setattr(engine, "_google_geocode", lookup)
    first, second = GeocodeTool(map_provider="google"), GeocodeTool(map_provider="google")
    for tool in (first, first, second):
        assert json.loads(asyncio.run(tool.execute("Station")).output)["lng"] == 4.0
    assert lookup.await_count == 2
    assert first.recommender is not second.recommender
    assert SearchPOITool().recommender.map_provider == "amap"


def test_search_poi_rating_flows_into_generate_recommendation_ranking(monkeypatch):
    import app.config as settings
    from app.agent.tools import GenerateRecommendationTool

    monkeypatch.setattr(settings, "config", SimpleNamespace(google_maps=SimpleNamespace(api_key="fixture")))
    search = AsyncMock(return_value=[
        {"name": "Low Rated Cafe", "location": "1,0", "address": "A", "biz_ext": {"rating": "3.2"}},
        {"name": "Top Rated Cafe", "location": "1,0", "address": "B", "biz_ext": {"rating": "4.9"}},
    ])
    monkeypatch.setattr(engine, "_google_search_pois", search)

    search_tool = SearchPOITool(map_provider="google")
    found = json.loads(asyncio.run(search_tool.execute(1.0, 0.0, "cafe")).output)
    rec_tool = GenerateRecommendationTool()
    ranked = json.loads(asyncio.run(rec_tool.execute(
        places=found["places"],
        center={"lng": 1.0, "lat": 0.0},
        keywords="cafe",
        use_llm_ranking=False,
    )).output)
    recs = ranked["recommendations"]
    assert [r["name"] for r in recs] == ["Top Rated Cafe", "Low Rated Cafe"]
    assert recs[0]["rating"] == "4.9"
    assert recs[0]["score"] > recs[1]["score"]
