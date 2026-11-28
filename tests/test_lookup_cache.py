import asyncio

from app.tool import meetspot_recommender as engine


def test_poi_cache_keeps_raw_results_and_separates_limits(monkeypatch):
    calls = []

    async def lookup(**request):
        count = request["offset"]
        calls.append(count)
        return [{"tag": ["original"]} for _ in range(count)]

    monkeypatch.setattr(engine, "_google_search_pois", lookup)
    tool = engine.CafeRecommender(map_provider="google", POI_CACHE_MAX=1)

    def search(limit):
        return asyncio.run(tool.search_pois("1,2", "coffee", offset=limit))

    search(1)[0]["tag"].append("mutated")
    assert search(1) == [{"tag": ["original"]}]
    assert len(search(2)) == 2
    assert len(search(1)) == 1
    assert calls == [1, 2, 1]


def test_map_failure_hides_request_details(monkeypatch):
    import aiohttp
    import pytest

    class FailedSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def get(self, url, params):
            raise aiohttp.ClientError(f"request failed with key {params['key']}")

    monkeypatch.setattr(aiohttp, "ClientSession", FailedSession)
    tool = engine.CafeRecommender(api_key="server-fixture")
    with pytest.raises(Exception) as failure:
        asyncio.run(tool.search_pois("1,2", "coffee"))
    assert "server-fixture" not in str(failure.value)
