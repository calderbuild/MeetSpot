"""Result labels and the icon colors used by existing recommendation pages."""

from typing import Any, Dict

from app.design_tokens import get_venue_theme
from app.i18n import get_translations


RESULT_ICON_COLORS = {
    "咖啡馆": "#9c6644",
    "图书馆": "#4a6fa5",
    "餐厅": "#e74c3c",
    "商场": "#8e44ad",
    "公园": "#27ae60",
    "电影院": "#34495e",
    "篮球场": "#f39c12",
    "健身房": "#e67e22",
    "KTV": "#FF1493",
    "博物馆": "#DAA520",
    "景点": "#17A2B8",
    "酒吧": "#2C3E50",
    "茶楼": "#52796F",
    "default": "#9c6644",
}

DEFAULT_LABELS = {
    "topic": "会面点",
    "icon_header": "bxs-map-pin",
    "icon_section": "bx-map-pin",
    "icon_card": "bxs-location-plus",
    "map_legend": "场所",
    "noun_singular": "场所",
    "noun_plural": "场所",
}

PLACE_TYPE_CONFIG_EN: Dict[str, Dict[str, str]] = {
    "咖啡馆": {
        "topic": "Cafe Meetup",
        "map_legend": "Cafes",
        "noun_singular": "cafe",
        "noun_plural": "cafes",
    },
    "图书馆": {
        "topic": "Library Meetup",
        "map_legend": "Libraries",
        "noun_singular": "library",
        "noun_plural": "libraries",
    },
    "餐厅": {
        "topic": "Food Meetup",
        "map_legend": "Restaurants",
        "noun_singular": "restaurant",
        "noun_plural": "restaurants",
    },
    "商场": {
        "topic": "Shopping Meetup",
        "map_legend": "Malls",
        "noun_singular": "mall",
        "noun_plural": "malls",
    },
    "公园": {
        "topic": "Park Meetup",
        "map_legend": "Parks",
        "noun_singular": "park",
        "noun_plural": "parks",
    },
    "电影院": {
        "topic": "Movie Meetup",
        "map_legend": "Cinemas",
        "noun_singular": "cinema",
        "noun_plural": "cinemas",
    },
    "篮球场": {
        "topic": "Court Meetup",
        "map_legend": "Basketball Courts",
        "noun_singular": "basketball court",
        "noun_plural": "basketball courts",
    },
    "健身房": {
        "topic": "Fitness Meetup",
        "map_legend": "Gyms",
        "noun_singular": "gym",
        "noun_plural": "gyms",
    },
    "KTV": {
        "topic": "KTV Meetup",
        "map_legend": "KTV Venues",
        "noun_singular": "KTV venue",
        "noun_plural": "KTV venues",
    },
    "博物馆": {
        "topic": "Museum Meetup",
        "map_legend": "Museums",
        "noun_singular": "museum",
        "noun_plural": "museums",
    },
    "景点": {
        "topic": "Sightseeing Meetup",
        "map_legend": "Attractions",
        "noun_singular": "attraction",
        "noun_plural": "attractions",
    },
    "酒吧": {
        "topic": "Nightlife Meetup",
        "map_legend": "Bars",
        "noun_singular": "bar",
        "noun_plural": "bars",
    },
    "茶楼": {
        "topic": "Teahouse Meetup",
        "map_legend": "Teahouses",
        "noun_singular": "teahouse",
        "noun_plural": "teahouses",
    },
    "default": {
        "topic": "Meeting Spots",
        "map_legend": "Venues",
        "noun_singular": "venue",
        "noun_plural": "venues",
    },
}

REQUIREMENT_LABELS_EN: Dict[str, str] = {
    "停车": "parking",
    "停车方便": "easy parking",
    "安静": "quiet",
    "环境安静": "quiet setting",
    "商务": "business-friendly",
    "适合商务": "business-friendly",
    "交通": "convenient transit",
    "WiFi": "Wi-Fi",
    "有WiFi": "Wi-Fi",
    "有Wi-Fi": "Wi-Fi",
    "包间": "private room",
    "有包间": "private room",
    "可以久坐": "good for long stays",
    "适合儿童": "family-friendly",
    "24小时营业": "24/7",
}

def normalize_language(language: str) -> str:
    """将语言参数归一化为 zh/en."""
    return "en" if str(language or "").lower().startswith("en") else "zh"

def get_primary_keyword(keywords: str) -> str:
    """从多关键词输入中提取主关键词."""
    tokens = [
        token.strip()
        for token in keywords.replace("、", " ").split()
        if token.strip()
    ]
    return tokens[0] if tokens else "场所"

def get_display_config(
    primary_keyword: str, language: str
) -> Dict[str, str]:
    """根据语言返回带显示文案的场所配置."""
    key = primary_keyword if primary_keyword in RESULT_ICON_COLORS else "default"
    cfg = dict(get_venue_theme(key))
    if key == "default":
        cfg.update(DEFAULT_LABELS)
    cfg["theme_primary"] = RESULT_ICON_COLORS[key]
    if normalize_language(language) == "en":
        cfg.update(
            PLACE_TYPE_CONFIG_EN.get(
                primary_keyword, PLACE_TYPE_CONFIG_EN["default"]
            )
        )
    return cfg

def result_text(language: str, key: str, default: str, **kwargs: Any) -> str:
    """读取结果页翻译文案，缺失时回退默认值."""
    template = get_translations(normalize_language(language)).get(
        key, default
    )
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return template

def translate_requirement_label(label: str, language: str) -> str:
    """将需求标签翻译为结果页展示语言."""
    if normalize_language(language) != "en":
        return label
    return REQUIREMENT_LABELS_EN.get(label, label)

def translate_keyword_label(keyword: str, language: str) -> str:
    """翻译结果页中展示的场景关键词."""
    if normalize_language(language) != "en":
        return keyword

    expanded = "扩大范围" in keyword
    base_keyword = keyword.replace("（扩大范围）", "").strip()
    extra_map = {
        "美食": "food venues",
        "场所": "venue",
    }
    if base_keyword in PLACE_TYPE_CONFIG_EN:
        translated = PLACE_TYPE_CONFIG_EN[base_keyword]["noun_singular"]
    else:
        translated = extra_map.get(base_keyword, base_keyword)
    return f"{translated} (expanded radius)" if expanded else translated
