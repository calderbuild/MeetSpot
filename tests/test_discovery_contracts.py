import asyncio
from unittest.mock import AsyncMock

import pytest

from app.tool import amap_client
from app.tool.meetspot_recommender import CafeRecommender


def test_amap_poi_resolution_preserves_names_coordinates_and_city(monkeypatch):
    response = {"status": "1", "pois": [
        {"name": "广场北站", "location": "1,2", "cityname": "甲市"},
        {"name": "广场", "location": "3,4", "cityname": "乙市", "adname": "南区", "pname": "丙省"},
    ]}
    send = AsyncMock(return_value=(200, response))
    monkeypatch.setattr(amap_client, "get_json", send)
    tool = CafeRecommender(api_key="fixture")
    located = asyncio.run(tool.geocode("广场"))
    assert located == {
        "location": "3,4", "formatted_address": "广场", "city": "乙市", "province": "丙省",
        "district": "南区", "name": "广场", "_source": "poi",
    }
    assert [call.args[0] for call in send.await_args_list] == ["place/text"]


def test_geocoding_fallback_retries_transient_failures_and_uses_the_enhanced_address(monkeypatch):
    expected = {"location": "1,2", "city": "北京市"}
    send = AsyncMock(side_effect=[
        (503, {}), (200, {"info": "CUQPS_HAS_EXCEEDED_THE_LIMIT"}),
        (503, {}), (200, {"status": "1", "geocodes": [expected]}),
    ])
    monkeypatch.setattr(amap_client, "get_json", send)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    tool = CafeRecommender(api_key="fixture")
    assert asyncio.run(tool.geocode("北大")) == expected
    assert [call.args[0] for call in send.await_args_list] == ["place/text", "geocode/geo", "geocode/geo", "geocode/geo"]
    for call in send.await_args_list[1:]:
        assert call.args[1]["address"] == "北京市海淀区北京大学"


@pytest.mark.parametrize("failure", [(503, {}), amap_client.AMapRequestError("transport")])
def test_failed_address_retries_are_bounded_and_can_be_retried_later(monkeypatch, failure):
    send = AsyncMock(side_effect=[(200, {"status": "1", "pois": []}), failure, failure, failure])
    monkeypatch.setattr(amap_client, "get_json", send)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    tool = CafeRecommender(api_key="fixture")
    assert asyncio.run(tool.geocode("江边")) is None
    assert send.await_count == 4
    send.side_effect = None
    send.return_value = (200, {"status": "1", "pois": [{"name": "江边", "location": "3,4"}]})
    assert asyncio.run(tool.geocode("江边"))["location"] == "3,4"
    assert send.await_count == 5


def test_smart_center_reports_real_density_transit_and_worst_commute(monkeypatch):
    tool = CafeRecommender(api_key="fixture")

    async def nearby(self, location, keywords, radius, types="", offset=20):
        if location == "0.0,0.0":
            return {"咖啡馆": [{}] * 10, "地铁站": [], "公交站": [{}] * 3}[keywords]
        return []

    monkeypatch.setattr(CafeRecommender, "search_pois", nearby)
    center, evaluation = asyncio.run(tool.calculate_smart_center([(-0.01, 0.0), (0.01, 0.0)]))
    assert center == pytest.approx((0, 0))
    best = evaluation["all_candidates"][0]
    assert best["details"]["scores"] == {
        "poi_density": 40,
        "transit": 15,
        "fairness": pytest.approx(24.440253667772062),
    }
    assert best["score"] == pytest.approx(evaluation["best_score"])
    assert best["score"] == pytest.approx(79.44025366777206)
    assert best["details"]["distances"] == pytest.approx(
        [1111.9492664455874, 1111.9492664455874]
    )
    assert best["details"]["max_distance"] == pytest.approx(1111.9492664455874)
