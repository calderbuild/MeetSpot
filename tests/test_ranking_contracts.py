from collections import Counter

import pytest

from app.ranking import rank_places


def test_scoring_breakdown_and_confidence_explain_the_order():
    direct = {
        "name": "星巴克", "type": "咖啡馆", "tag": "免费停车",
        "location": "0,0", "biz_ext": {"rating": "4.5", "review_count": "99"},
        "photos": ["1", "2", "3", "4"],
    }
    inferred = {"name": "市立图书馆", "location": "0.1,0", "biz_ext": {"rating": "待评"}}
    ranked = rank_places([inferred, direct], (0, 0), "停车 WiFi", "咖啡馆", language="en")
    assert ranked == [direct, inferred]
    assert direct["_score_breakdown"] == {
        "base": 27, "popularity": 16, "distance": 25, "scenario": 8, "requirement": 6,
    }
    assert direct["_score"] == 82
    assert direct["_requirement_confidence"] == {"停车": "high", "WiFi": "medium"}
    assert direct["_has_rating"] and direct["_raw_rating"] == 4.5
    assert direct["_review_count"] == 99 and direct["_photo_count"] == 4
    assert "4.5" in direct["_recommendation_reason"]
    assert inferred["_raw_rating"] == 3.5 and not inferred["_has_rating"]
    assert inferred["_requirement_confidence"] == {"WiFi": "low"}
    assert inferred["_score_breakdown"]["distance"] == 5


def test_duplicate_branches_and_multiple_categories_leave_room_for_other_venues():
    places = [
        {"name": f"连锁({i})", "location": "0,0", "_source_keyword": "餐厅"}
        for i in range(5)
    ] + [
        {"name": f"球场{i}", "location": "0.03,0", "_source_keyword": "篮球场"}
        for i in range(6)
    ]
    ranked = rank_places(places, (0, 0), "", "餐厅 篮球场")
    assert Counter(p["_source_keyword"] for p in ranked) == {"餐厅": 4, "篮球场": 4}
    assert [p.get("_diversity_penalty", 0) for p in places[:5]] == [0, 5, 10, 15, 15]
    assert all(p["_score_breakdown"]["scenario"] == 15 for p in ranked)
    assert [p["_score"] for p in ranked] == sorted((p["_score"] for p in ranked), reverse=True)


METERS_PER_DEGREE_EQUATOR = 111194.92664455874


@pytest.mark.parametrize(
    ("lng", "expected"), [(0, 25), (1500 / METERS_PER_DEGREE_EQUATOR, 17.9), (1, 5)]
)
def test_distance_decay_is_measured_in_meters(lng, expected):
    [place] = rank_places([{"name": "固定地点", "location": f"{lng},0"}], (0, 0), "", "")
    assert place["_distance"] == pytest.approx(lng * METERS_PER_DEGREE_EQUATOR, rel=1e-5)
    assert place["_score_breakdown"]["distance"] == expected


def test_distance_filter_is_hard_while_an_unmatched_price_filter_is_soft():
    near = {"name": "中心", "location": "0,0", "biz_ext": {"cost": "人均120元"}}
    far = {"name": "外围", "location": "1,1", "biz_ext": {"cost": "30"}}
    ranked = rank_places([far, near], (0, 0), "", "", price_range="economy", max_distance=100)
    assert ranked == [near]
    assert rank_places([far], (0, 0), "", "", max_distance=100) == []


def test_rating_and_cost_extraction_support_both_biz_ext_and_top_level_agent_fields():
    rule_high = {"name": "高分店", "location": "0,0", "biz_ext": {"rating": "4.8"}}
    rule_low = {"name": "低分店", "location": "0,0", "biz_ext": {"rating": "3.9"}}
    agent_high = {"name": "Agent高分", "location": "0,0", "rating": "4.9", "cost": "¥35"}
    agent_na = {"name": "Agent无评", "location": "0,0", "rating": "N/A", "cost": "¥180"}

    filtered = rank_places([rule_low, rule_high, agent_na], (0, 0), "", "", min_rating=4.5)
    assert [p["name"] for p in filtered] == ["高分店"]

    agent_ranked = rank_places([agent_na, agent_high], (0, 0), "", "", price_range="economy")
    assert [p["name"] for p in agent_ranked] == ["Agent高分"]
    assert agent_high["_has_rating"] and agent_high["_raw_rating"] == 4.9
    assert agent_high["_score_breakdown"]["base"] == 29.4
