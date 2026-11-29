"""Exercise the HTTP contract through ranking, page publication and static delivery."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api import index, quota
from app import recommendation_ai
from app.tool import meetspot_recommender


@pytest.mark.parametrize(("lang", "map_script"), [("zh", "AMapLoader.load"), ("en", "google.maps.Map")])
def test_recommendation_url_serves_the_ranked_venue(monkeypatch, tmp_path, lang, map_script):
    config = SimpleNamespace(
        amap=SimpleNamespace(api_key="server-fixture"),
        google_maps=SimpleNamespace(api_key="google-fixture"),
    )
    monkeypatch.setattr(index, "config", config)
    monkeypatch.setattr(meetspot_recommender, "config", config)
    monkeypatch.setattr(quota, "FREE_DAILY_LIMIT", 0)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "workspace").mkdir()

    async def search(self, *args, **kwargs):
        return [{
            "name": "Station Coffee", "address": "8 Station Road",
            "location": "116.318,39.997", "biz_ext": {"rating": "4.7"},
        }]

    async def transport(*args, **kwargs):
        return "<li>Station Road</li>"

    monkeypatch.setattr(meetspot_recommender.CafeRecommender, "search_pois", search)
    monkeypatch.setattr(recommendation_ai, "generate_transport_tips", transport)
    client = TestClient(index.app)
    response = client.post("/api/find_meetspot", json={
        "locations": ["Station A", "Station B"], "language": lang,
        "location_coords": [
            {"name": "Station A", "address": "1 Station Road", "lng": 116.310, "lat": 39.992},
            {"name": "Station B", "address": "9 Station Road", "lng": 116.326, "lat": 40.003},
        ],
    })
    assert response.status_code == 200
    result = response.json()
    assert result["success"] and result["mode"] == "rule_llm"
    assert "Station Coffee" in result["output"]
    assert result["html_url"].startswith("/workspace/js_src/place_recommendation_")
    page = client.get(result["html_url"])
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "Station Coffee" in page.text and map_script in page.text
    assert "server-fixture" not in page.text
    assert "⭐28" in page.text and "📍25" in page.text


def test_result_page_handles_missing_or_malformed_venue_coordinates(monkeypatch):
    import asyncio
    from app import result_page

    async def transport(*args, **kwargs):
        return "<li>Tips</li>"

    monkeypatch.setattr(recommendation_ai, "generate_transport_tips", transport)
    html_output = asyncio.run(result_page.ResultPage(
        locations=[{"name": "A", "formatted_address": "Addr A", "lng": 116.3, "lat": 39.9}],
        places=[
            {"name": "No Coord Cafe", "address": "Addr 1", "location": "", "biz_ext": {"rating": "4.5"}},
            {"name": "Bad Coord Cafe", "address": "Addr 2", "location": "invalid", "biz_ext": {"rating": "4.2"}},
        ],
        center_point=(116.3, 39.9),
        user_requirements="",
        keywords="咖啡馆",
        language="zh",
    ).render())
    assert "No Coord Cafe" in html_output and "Bad Coord Cafe" in html_output
    assert "未知距离" in html_output


def test_transport_advice_renders_model_text_as_text(monkeypatch):
    import asyncio

    class Model:
        async def ask(self, **kwargs):
            return """[{"icon": "bx-walk", "text": "Take the A & B exit <west>."}]"""

    monkeypatch.setattr(recommendation_ai, "_get_llm", Model)
    tips = asyncio.run(recommendation_ai.generate_transport_tips(
        [], (1.0, 2.0), ["Station"], "cafe", language="en",
    ))
    assert "<i class='bx bx-walk'></i>Take the A &amp; B exit &lt;west&gt;." in tips
