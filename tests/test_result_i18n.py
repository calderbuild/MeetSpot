import asyncio
import html
import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest

from api.recommendations import MeetSpotRequest
from app import result_page
from app.i18n import get_translations
from types import SimpleNamespace


def _sample_locations():
    return [
        {
            "name": "Peking University",
            "formatted_address": "No. 5 Yiheyuan Road, Haidian, Beijing",
            "location": "116.3100,39.9920",
            "lng": 116.3100,
            "lat": 39.9920,
            "city": "Beijing",
        },
        {
            "name": "Tsinghua University",
            "formatted_address": "Qinghua Yuan, Haidian, Beijing",
            "location": "116.3260,40.0030",
            "lng": 116.3260,
            "lat": 40.0030,
            "city": "Beijing",
        },
    ]


def _sample_places():
    return [
        {
            "name": "Manner Coffee",
            "location": "116.3180,39.9970",
            "address": "B1, Zhongguancun Plaza, Beijing",
            "business_hours": "08:00-21:00",
            "tel": "010-12345678",
            "tag": ["咖啡馆", "WiFi", "安静"],
            "biz_ext": {"rating": "4.7"},
            "_matched_requirements": ["安静", "WiFi"],
            "_requirement_confidence": {"安静": "high", "WiFi": "medium"},
            "_recommendation_reason": "Closest option, only 420m away · Matches your quiet, Wi-Fi needs",
            "_score": 91,
            "_score_breakdown": {
                "base": 28,
                "distance": 24,
                "popularity": 18,
                "scenario": 13,
                "requirement": 8,
            },
        }
    ]


def _stub_transport_tips(monkeypatch):
    async def _fake_transport_tips(*args, **kwargs):
        return "<li><i class='bx bx-train'></i>Take Metro Line 4 and arrive 10 minutes early</li>"

    monkeypatch.setattr("app.recommendation_ai.generate_transport_tips", _fake_transport_tips)


def test_generate_html_content_english(monkeypatch):
    _stub_transport_tips(monkeypatch)

    html = asyncio.run(
        result_page.ResultPage(
            locations=_sample_locations(),
            places=_sample_places(),
            center_point=(116.3180, 39.9975),
            user_requirements="quiet with Wi-Fi",
            keywords="咖啡馆",
            participant_locations=["Peking University", "Tsinghua University"],
            language="en",
        ).render()
    )

    assert '<html lang="en">' in html
    assert "Recommendation Summary" in html
    assert "Participant Locations" in html
    assert "Map Overview" in html
    assert "Travel & Parking Tips" in html
    assert "AI Search Process" in html
    assert "Step 4: POI Search" in html
    assert "Search Again" in html
    assert "Copy Link" in html
    assert "Navigate" in html
    assert "Closest option" in html
    assert "quiet" in html
    assert "推荐摘要" not in html


def test_generate_html_content_chinese(monkeypatch):
    _stub_transport_tips(monkeypatch)

    html = asyncio.run(
        result_page.ResultPage(
            locations=_sample_locations(),
            places=_sample_places(),
            center_point=(116.3180, 39.9975),
            user_requirements="环境安静 有WiFi",
            keywords="咖啡馆",
            participant_locations=["北京大学", "清华大学"],
            language="zh",
        ).render()
    )

    assert '<html lang="zh-CN">' in html
    assert "推荐摘要" in html
    assert "交通与停车建议" in html
    assert "AI 搜索过程" in html


def test_format_result_text_english():
    result_text = result_page.format_result_text(
        locations=_sample_locations(),
        places=_sample_places(),
        html_path="workspace/js_src/place_recommendation_test.html",
        keywords="咖啡馆",
        language="en",
    )

    assert "Recommended cafes" in result_text
    assert "Rating: 4.7" in result_text
    assert "HTML page: place_recommendation_test.html" in result_text


def test_result_translation_keys_exist():
    zh = get_translations("zh")
    en = get_translations("en")
    required_keys = [
        "result.nav.research",
        "result.summary.title",
        "result.section.locations",
        "result.section.map",
        "result.section.venues",
        "result.transport.title",
        "result.place.rating_label",
        "result.empty.title",
        "result.footer.text",
    ]

    for key in required_keys:
        assert key in zh
        assert key in en


def test_meetspot_request_accepts_language():
    request = MeetSpotRequest(locations=["A", "B"], language="en")
    assert request.language == "en"


def test_amap_result_embeds_only_the_browser_key(monkeypatch):
    _stub_transport_tips(monkeypatch)
    monkeypatch.setattr(result_page, "config", SimpleNamespace(amap=SimpleNamespace(api_key="server-fixture")))
    monkeypatch.setenv("AMAP_JS_API_KEY", "browser-fixture")
    page = asyncio.run(result_page.ResultPage(
        _sample_locations(), [], (116.3180, 39.9975), "", "咖啡馆",
    ).render())
    assert 'key: "browser-fixture"' in page
    assert "server-fixture" not in page


def test_google_map_includes_heat_cells_and_english_labels(monkeypatch):
    _stub_transport_tips(monkeypatch)
    page = result_page.ResultPage(
        _sample_locations(), _sample_places(), (116.318, 39.9975), "", "restaurant",
        language="en", map_provider="google", google_api_key="browser-fixture",
        heat_cells=[{"lat": 39.99, "lng": 116.31, "heat": 0.75}],
    )
    rendered = asyncio.run(page.render())
    assert 'GOOGLE_MAPS_API_KEY = "browser-fixture"' in rendered
    assert 'var HEAT_CELLS = [{"lat": 39.99, "lng": 116.31, "heat": 0.75}]' in rendered
    assert "Shared taste (Qloo)" in rendered
    assert "AMapLoader.load" not in rendered


@pytest.mark.parametrize(
    ("language", "subtitle", "search_label"),
    [("en", "Best meeting cafes selected for your group", "Search Again"),
     ("zh", "为您找到的最佳会面咖啡馆", "重新搜索")],
)
def test_page_renders_with_incomplete_translations(monkeypatch, language, subtitle, search_label):
    from app import i18n

    _stub_transport_tips(monkeypatch)
    page = result_page.ResultPage(
        _sample_locations(), [], (116.318, 39.9975), "", "咖啡馆", language=language,
    )
    monkeypatch.setitem(i18n._cache, language, {})
    rendered = asyncio.run(page.render())
    assert subtitle in rendered
    assert search_label in rendered

    # Preserve the result formatter's behavior for an unrecognized placeholder.
    monkeypatch.setitem(i18n._cache, language, {"result.header.subtitle": "{unavailable}"})
    assert "{unavailable}" in asyncio.run(page.render())


@pytest.mark.parametrize(
    ("provider", "label_assignment"),
    [("google", "var BEST_POINT_LABEL = "), ("amap", "labelText = ")],
)
def test_script_and_copy_labels_preserve_plain_text(monkeypatch, provider, label_assignment):
    from app import i18n

    _stub_transport_tips(monkeypatch)
    label = """Ryan's "A & B" <group>"""
    monkeypatch.setitem(i18n._cache, "en", {
        **get_translations("en"), "result.map.best_point": label, "result.nav.copied": label,
    })
    page = result_page.ResultPage(
        _sample_locations(), [], (116.318, 39.9975), "", "咖啡馆",
        map_provider=provider, language="en",
    )
    rendered = asyncio.run(page.render())
    assignment = re.search(re.escape(label_assignment) + r'(".*")', rendered)
    assert assignment
    value = json.loads(assignment.group(1))
    assert value == label
    copied_label = re.search(r'data-copied-label="([^"]*)"', rendered)
    assert copied_label and html.unescape(copied_label.group(1)) == label

@pytest.mark.parametrize("language", ["en", "zh"])
def test_result_fields_round_trip_across_html_map_and_schema(monkeypatch, language):
    _stub_transport_tips(monkeypatch)
    text = """River & "Sky" <Gallery>: Ada's"""
    loc = {**_sample_locations()[0], "name": text, "formatted_address": text}
    place = {
        **_sample_places()[0], "name": text, "address": text,
        "business_hours": text, "tel": text, "tag": [text],
        "_matched_requirements": [text], "_recommendation_reason": text,
    }
    commute = {"transport_mode": "TRANSIT", "attempts": [{
        "accepted": True, "label": text,
        "durations": [{"participant": text, "duration_minutes": 15}],
    }]}
    keyword = "<Gallery>&Map"
    page = result_page.ResultPage(
        [loc], [place], (116.318, 39.9975), "WiFi " + text, keyword,
        language=language, commute_check=commute, fallback_used=True, fallback_keyword=keyword,
    )
    rendered = asyncio.run(page.render())
    assert "<Gallery>" not in rendered
    for pattern in (
        r'<td>1</td><td>(.*?)</td>',
        r'<h3 class="cafe-name">(.*?)</h3>',
        r"<span class='cafe-tag'>(.*?)</span>",
        r'<div class="ai-place-name">(.*?)</div>',
        r"<span class=''>((?:.*?): 15min)</span>",
    ):
        match = re.search(pattern, rendered)
        assert match and html.unescape(match[1]) in (text, text + ": 15min")
    assert keyword in html.unescape(re.search(r'<span class="fallback-notice-keyword">(.*?)</span>', rendered)[1])
    reason = re.search(r'<div class="cafe-reason">.*?<span>(.*?)</span>', rendered, re.S)
    assert reason and html.unescape(reason[1]) == text
    marker_data = json.loads(re.search(r'var markersData = (.*);', rendered)[1])
    assert marker_data[1]["label"] == text
    assert marker_data[2]["name"] == text
    schema = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', rendered, re.S)[1])
    assert schema["@graph"][0]["name"] == text
    href = html.unescape(re.search(r'href="(https://uri\.amap\.com/marker[^"]*)"', rendered)[1])
    assert parse_qs(urlsplit(href).query)["name"] == [text]
    assert text in result_page.format_result_text([loc], [place], "page.html", text, language=language)


def test_taste_reason_is_plain_text_until_rendered():
    reason = result_page.taste_reason({"_taste": {
        "fair_pct": 1.0, "pool": 1, "people": [{"name": "A & B", "because": {"name": "<Gallery>"}}],
    }})
    assert "A & B via <Gallery>" in reason
