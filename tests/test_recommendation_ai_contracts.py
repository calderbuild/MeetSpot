import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import recommendation_ai as ai


def test_model_ranking_combines_scores_and_preserves_unrated_candidates(monkeypatch):
    places = [
        {"name": "Quiet cafe", "_score": 90},
        {"name": "Central cafe", "_score": 60},
        {"name": "Backup", "_score": 75},
    ]
    reply = [
        {"id": 0, "llm_score": 40, "reason": "quiet"},
        {"id": 1, "llm_score": 90, "reason": "central"},
    ]
    ask = AsyncMock(return_value=SimpleNamespace(content=f"```json\n{json.dumps(reply)}\n```"))
    monkeypatch.setattr(ai, "_get_llm", lambda: SimpleNamespace(ask=ask))
    ranked = asyncio.run(ai.rerank_places(places, "quiet", ["East", "West"], "cafe"))
    assert [(p["name"], p["_final_score"], p["_llm_reason"]) for p in ranked] == [
        ("Central cafe", 78, "central"), ("Quiet cafe", 60, "quiet"), ("Backup", 30, ""),
    ]
    prompt = ask.await_args.kwargs["messages"][0].content
    assert all(word in prompt for word in ("Quiet cafe", "East", "West", "Backup"))


@pytest.mark.parametrize("response", [None, "unstructured prose", TimeoutError()])
def test_enrichment_failures_preserve_rule_order_and_localized_travel_advice(monkeypatch, response):
    ask = AsyncMock(side_effect=response) if isinstance(response, Exception) else AsyncMock(return_value=response)
    monkeypatch.setattr(ai, "_get_llm", lambda: SimpleNamespace(ask=ask))
    places = [{"name": "First", "_score": 51}, {"name": "Second", "_score": 50}]
    assert asyncio.run(ai.rerank_places(places, "", [], "", top_n=1)) == [places[0]]
    for lang, expected in [("en", "Google Maps"), ("zh", "高德地图")]:
        tips = asyncio.run(ai.generate_transport_tips(places, (1, 2), [], "", lang))
        assert expected in tips and "<li>" in tips


def test_no_model_preserves_limit_and_does_not_fabricate_a_score(monkeypatch):
    monkeypatch.setattr(ai, "_get_llm", lambda: None)
    places = [{"name": "First"}, {"name": "Second"}]
    assert asyncio.run(ai.rerank_places(places, "", [], "cafe", top_n=1)) == [{"name": "First"}]
    assert "Google Maps" in asyncio.run(ai.generate_transport_tips([], (1, 2), [], "", "en-GB"))


def test_transport_tips_keep_model_text_outside_markup(monkeypatch):
    reply = [{"icon": "bx-train", "text": "Use Gate <A> & exit"}]
    ask = AsyncMock(return_value=json.dumps(reply))
    monkeypatch.setattr(ai, "_get_llm", lambda: SimpleNamespace(ask=ask))
    tips = asyncio.run(ai.generate_transport_tips([{"name": "Station Cafe"}], (1, 2), ["East"], "咖啡馆", "en"))
    assert "Use Gate &lt;A&gt; &amp; exit" in tips
    prompt = ask.await_args.kwargs["messages"][0].content
    assert all(word in prompt for word in ("Station Cafe", "East", "Venue type: cafe"))
