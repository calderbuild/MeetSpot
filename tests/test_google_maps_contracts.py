import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.tool import google_maps_client as maps


@pytest.fixture
def http(monkeypatch):
    factory = MagicMock()
    session = MagicMock(spec=maps.aiohttp.ClientSession)
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(maps.aiohttp, "ClientSession", factory)
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    return session


def respond(request, payload, status=200):
    response = request.return_value.__aenter__.return_value
    response.status = status
    response.json = AsyncMock(return_value=payload)
    return response


def test_geocode_normalizes_longitude_first_and_prefers_locality(http, monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fixture-from-env")
    respond(
        http.get,
        {
            "status": "OK",
            "results": [
                {
                    "geometry": {"location": {"lat": 0, "lng": -12.5}},
                    "formatted_address": "Main Station",
                    "address_components": [
                        {
                            "types": ["administrative_area_level_1"],
                            "long_name": "District",
                        },
                        {"types": ["locality"], "long_name": "Town"},
                    ],
                }
            ],
        },
    )
    result = asyncio.run(maps.google_geocode("Main", api_key="explicit-fixture"))
    http.get.assert_called_once_with(
        maps.GEOCODE_BASE, params={"address": "Main", "key": "explicit-fixture"}
    )
    assert result == {
        "location": "-12.5,0",
        "formatted_address": "Main Station",
        "city": "Town",
        "_source": "google",
    }


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (503, {}),
        (200, {"status": "ZERO_RESULTS"}),
        (200, {"status": "OK", "results": []}),
        (200, {"status": "OK", "results": [{"geometry": {"location": {"lat": 1}}}]}),
    ],
)
def test_unavailable_or_incomplete_geocodes_return_none(http, status, payload):
    response = respond(http.get, payload, status)
    assert asyncio.run(maps.google_geocode("Main", api_key="fixture")) is None
    http.get.assert_called_once()
    assert response.json.await_count == int(status == 200)


def test_text_search_request_and_normalized_poi(http, monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fixture-from-env")
    respond(
        http.post,
        {
            "places": [
                {"displayName": {"text": "Missing coordinates"}},
                {
                    "displayName": {"text": "Park Cafe"},
                    "formattedAddress": "Park Road",
                    "location": {"latitude": 0, "longitude": -2.5},
                    "rating": 4.7,
                    "userRatingCount": 12,
                    "primaryType": "cafe",
                    "types": ["food"],
                    "googleMapsUri": "https://example.invalid/place",
                    "photos": [{"name": "places/sample/photos/front"}],
                },
            ]
        },
    )
    result = asyncio.run(
        maps.google_search_pois("-2.5,0", "quiet cafe", radius=90000, offset=60)
    )
    http.post.assert_called_once()
    args, kwargs = http.post.call_args
    assert args == (maps.PLACES_TEXT,)
    assert kwargs["json"] == {
        "textQuery": "quiet cafe",
        "maxResultCount": 20,
        "locationBias": {
            "circle": {
                "center": {"latitude": 0, "longitude": -2.5},
                "radius": 50000,
            }
        },
    }
    assert kwargs["headers"]["X-Goog-Api-Key"] == "fixture-from-env"
    assert {
        "places.displayName",
        "places.location",
        "places.photos",
        "places.userRatingCount",
    } <= set(kwargs["headers"]["X-Goog-FieldMask"].split(","))
    (poi,) = result
    photos = poi.pop("photos")
    assert poi == {
        "name": "Park Cafe",
        "address": "Park Road",
        "location": "-2.5,0",
        "type": "cafe",
        "tag": "cafe;food",
        "biz_ext": {"rating": "4.7", "review_count": "12", "cost": ""},
        "google_maps_uri": "https://example.invalid/place",
        "_source": "google",
    }
    assert len(photos) == 1 and "/places/sample/photos/front/media?" in photos[0]["url"]


def test_nearby_search_uses_restriction_and_type_filters(http):
    respond(http.post, {"places": []})
    assert (
        asyncio.run(
            maps.google_search_pois(
                "-2.5,0",
                "",
                types="park, museum, ",
                radius=0,
                offset=0,
                api_key="fixture",
            )
        )
        == []
    )
    args, kwargs = http.post.call_args
    assert args == (maps.PLACES_NEARBY,)
    assert kwargs["json"] == {
        "includedTypes": ["park", "museum"],
        "maxResultCount": 1,
        "locationRestriction": {
            "circle": {
                "center": {"latitude": 0, "longitude": -2.5},
                "radius": 100,
            }
        },
    }


def test_missing_key_or_malformed_coordinates_skip_requests(http):
    assert asyncio.run(maps.google_geocode("station")) is None
    assert asyncio.run(maps.google_search_pois("1,2", "park")) == []
    for invalid in ("missing", "abc,1"):
        assert (
            asyncio.run(maps.google_search_pois(invalid, "park", api_key="fixture"))
            == []
        )
    http.get.assert_not_called()
    http.post.assert_not_called()


def test_provider_transport_and_status_fail_soft(http):
    http.get.side_effect = TimeoutError()
    assert asyncio.run(maps.google_geocode("station", api_key="fixture")) is None
    http.get.assert_called_once()
    respond(http.post, {}, status=429)
    assert asyncio.run(maps.google_search_pois("1,2", "park", api_key="fixture")) == []
    response = respond(http.post, {})
    response.json.side_effect = ValueError("invalid response")
    assert asyncio.run(maps.google_search_pois("1,2", "park", api_key="fixture")) == []
    assert http.post.call_count == 2
    response.json.assert_awaited_once()
