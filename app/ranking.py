"""Filter, score and diversify candidate venues for both recommendation modes."""

import math
import re
from typing import Dict, List, Optional, Tuple

from app.geography import distance_meters
from app.logger import logger
from app.venue_display import normalize_language, translate_keyword_label, translate_requirement_label


# ========== 品牌特征知识库 ==========
# 用于三层匹配算法的第二层：基于品牌特征的需求推断
# 分值范围 0.0-1.0，>=0.7 视为满足需求
BRAND_FEATURES: Dict[str, Dict[str, float]] = {
    # ========== 咖啡馆 (15个) ==========
    "星巴克": {"安静": 0.8, "WiFi": 1.0, "商务": 0.7, "停车": 0.3, "可以久坐": 0.9},
    "瑞幸": {"安静": 0.4, "WiFi": 0.7, "商务": 0.4, "停车": 0.3, "可以久坐": 0.5},
    "Costa": {"安静": 0.9, "WiFi": 1.0, "商务": 0.8, "停车": 0.4, "可以久坐": 0.9},
    "漫咖啡": {"安静": 0.9, "WiFi": 0.9, "商务": 0.6, "停车": 0.5, "可以久坐": 1.0},
    "太平洋咖啡": {
        "安静": 0.8,
        "WiFi": 0.9,
        "商务": 0.7,
        "停车": 0.4,
        "可以久坐": 0.8,
    },
    "Manner": {"安静": 0.5, "WiFi": 0.6, "商务": 0.4, "停车": 0.2, "可以久坐": 0.3},
    "Seesaw": {"安静": 0.8, "WiFi": 0.9, "商务": 0.6, "停车": 0.3, "可以久坐": 0.8},
    "M Stand": {
        "安静": 0.7,
        "WiFi": 0.8,
        "商务": 0.5,
        "停车": 0.3,
        "可以久坐": 0.7,
    },
    "Tims": {"安静": 0.6, "WiFi": 0.8, "商务": 0.5, "停车": 0.4, "可以久坐": 0.6},
    "上岛咖啡": {
        "安静": 0.9,
        "WiFi": 0.8,
        "商务": 0.8,
        "停车": 0.6,
        "可以久坐": 0.9,
        "包间": 0.7,
    },
    "Zoo Coffee": {
        "安静": 0.7,
        "WiFi": 0.8,
        "商务": 0.5,
        "停车": 0.4,
        "可以久坐": 0.8,
        "适合儿童": 0.6,
    },
    "猫屎咖啡": {
        "安静": 0.8,
        "WiFi": 0.8,
        "商务": 0.6,
        "停车": 0.4,
        "可以久坐": 0.8,
    },
    "皮爷咖啡": {
        "安静": 0.7,
        "WiFi": 0.8,
        "商务": 0.5,
        "停车": 0.3,
        "可以久坐": 0.7,
    },
    "咖世家": {"安静": 0.8, "WiFi": 0.9, "商务": 0.7, "停车": 0.4, "可以久坐": 0.8},
    "挪瓦咖啡": {
        "安静": 0.5,
        "WiFi": 0.6,
        "商务": 0.4,
        "停车": 0.2,
        "可以久坐": 0.4,
    },
    # ========== 中餐厅 (15个) ==========
    "海底捞": {
        "包间": 0.9,
        "停车": 0.8,
        "安静": 0.2,
        "适合儿童": 0.9,
        "24小时营业": 0.3,
    },
    "西贝": {"包间": 0.7, "停车": 0.6, "安静": 0.5, "适合儿童": 0.7},
    "外婆家": {"包间": 0.5, "停车": 0.5, "安静": 0.3, "适合儿童": 0.6},
    "绿茶": {"包间": 0.4, "停车": 0.5, "安静": 0.4, "适合儿童": 0.5},
    "小龙坎": {"包间": 0.6, "停车": 0.5, "安静": 0.2, "适合儿童": 0.4},
    "呷哺呷哺": {"包间": 0.0, "停车": 0.4, "安静": 0.3, "适合儿童": 0.5},
    "大龙燚": {"包间": 0.5, "停车": 0.5, "安静": 0.2, "适合儿童": 0.4},
    "眉州东坡": {
        "包间": 0.8,
        "停车": 0.7,
        "安静": 0.6,
        "适合儿童": 0.7,
        "商务": 0.7,
    },
    "全聚德": {"包间": 0.9, "停车": 0.7, "安静": 0.6, "适合儿童": 0.6, "商务": 0.8},
    "大董": {"包间": 0.9, "停车": 0.8, "安静": 0.8, "商务": 0.9},
    "鼎泰丰": {"包间": 0.5, "停车": 0.6, "安静": 0.6, "适合儿童": 0.7},
    "南京大牌档": {"包间": 0.6, "停车": 0.5, "安静": 0.3, "适合儿童": 0.6},
    "九毛九": {"包间": 0.4, "停车": 0.5, "安静": 0.4, "适合儿童": 0.6},
    "太二酸菜鱼": {"包间": 0.0, "停车": 0.4, "安静": 0.3, "适合儿童": 0.4},
    "湘鄂情": {"包间": 0.8, "停车": 0.7, "安静": 0.5, "商务": 0.7},
    # ========== 西餐/快餐 (10个) ==========
    "麦当劳": {"停车": 0.5, "WiFi": 0.8, "适合儿童": 0.9, "24小时营业": 0.8},
    "肯德基": {"停车": 0.5, "WiFi": 0.7, "适合儿童": 0.9, "24小时营业": 0.6},
    "必胜客": {"包间": 0.3, "停车": 0.5, "适合儿童": 0.8, "安静": 0.5},
    "萨莉亚": {"停车": 0.4, "适合儿童": 0.7, "安静": 0.4},
    "汉堡王": {"停车": 0.4, "WiFi": 0.6, "适合儿童": 0.7},
    "赛百味": {"停车": 0.3, "WiFi": 0.5, "可以久坐": 0.4},
    "棒约翰": {"停车": 0.4, "适合儿童": 0.7, "包间": 0.2},
    "达美乐": {"停车": 0.3, "适合儿童": 0.6},
    "DQ": {"适合儿童": 0.9, "停车": 0.4},
    "哈根达斯": {"适合儿童": 0.7, "安静": 0.6, "可以久坐": 0.5},
    # ========== 奶茶/饮品 (8个) ==========
    "喜茶": {"安静": 0.4, "可以久坐": 0.5, "停车": 0.3},
    "奈雪的茶": {"安静": 0.5, "可以久坐": 0.6, "停车": 0.4, "WiFi": 0.6},
    "茶百道": {"安静": 0.3, "可以久坐": 0.3, "停车": 0.2},
    "一点点": {"安静": 0.2, "可以久坐": 0.2, "停车": 0.2},
    "蜜雪冰城": {"安静": 0.2, "可以久坐": 0.2, "停车": 0.2},
    "茶颜悦色": {"安静": 0.4, "可以久坐": 0.4, "停车": 0.3},
    "古茗": {"安静": 0.3, "可以久坐": 0.3, "停车": 0.2},
    "CoCo": {"安静": 0.3, "可以久坐": 0.3, "停车": 0.2},
    # ========== 场所类型默认特征 (以下划线开头) ==========
    "_图书馆": {"安静": 1.0, "WiFi": 0.9, "可以久坐": 1.0},
    "_书店": {"安静": 1.0, "可以久坐": 0.8, "WiFi": 0.5},
    "_商场": {"停车": 0.9, "交通": 0.8, "适合儿童": 0.7},
    "_酒店": {"安静": 0.9, "商务": 0.9, "停车": 0.8, "WiFi": 0.9, "包间": 0.8},
    "_电影院": {"停车": 0.7, "适合儿童": 0.6},
    "_KTV": {"包间": 1.0, "停车": 0.6, "24小时营业": 0.5},
    "_健身房": {"停车": 0.6, "WiFi": 0.5},
    "_网咖": {"WiFi": 1.0, "24小时营业": 0.8, "可以久坐": 0.9},
    "_便利店": {"24小时营业": 0.9},
}

def _extract_price_number(cost: str) -> Optional[float]:
    """从价格文本提取数字，如 '¥30'、'人均50元'、'¥50-80'。"""
    match = re.search(r"\d+(?:\.\d+)?", cost or "")
    return float(match.group()) if match else None

def _extract_rating(place: Dict) -> float:
    """从 biz_ext.rating 或顶层 rating 安全提取数值评分，无效时返回 0.0。"""
    biz_ext = place.get("biz_ext") or {}
    for candidate in (biz_ext.get("rating"), place.get("rating")):
        if candidate in (None, "", "N/A"):
            continue
        try:
            value = float(candidate)
            if value > 0:
                return value
        except (ValueError, TypeError):
            continue
    return 0.0


def _calculate_base_score(place: Dict) -> Tuple[float, float]:
    """计算基础评分 (满分30分)

    Returns:
        (score, raw_rating): 评分和原始rating值
    """
    rating = _extract_rating(place)

    # 无评分场所使用默认3.5分
    if rating == 0:
        rating = 3.5
        place["_has_rating"] = False
    else:
        place["_has_rating"] = True

    # 评分归一化到30分 (rating范围1-5)
    score = min(rating, 5) * 6
    return score, rating

def _calculate_popularity_score(place: Dict) -> Tuple[float, int, int]:
    """计算热度分 (满分20分)

    基于评论数和图片数
    Returns:
        (score, review_count, photo_count): 热度分和原始数据
    """
    biz_ext = place.get("biz_ext", {}) or {}

    # 评论数
    review_count_str = biz_ext.get("review_count", "0") or "0"
    try:
        review_count = int(review_count_str)
    except (ValueError, TypeError):
        review_count = 0

    # 图片数 (高德API的photos字段)
    photos = place.get("photos", []) or []
    photo_count = len(photos) if isinstance(photos, list) else 0

    # 对数计算避免大数压倒一切
    # log10(100) = 2, log10(1000) = 3
    review_score = math.log10(review_count + 1) * 5 if review_count > 0 else 0
    photo_score = min(photo_count * 2, 6)  # 最多3张图贡献6分

    score = min(20, review_score + photo_score)
    return score, review_count, photo_count

def _calculate_distance_score_v2(
    place: Dict, center_point: Tuple[float, float]
) -> Tuple[float, float]:
    """计算距离分 (满分25分) - 非线性衰减

    Returns:
        (score, distance): 距离分和实际距离(米)
    """
    location = place.get("location", "")
    if not location or "," not in location:
        return 0, float("inf")

    try:
        lng_str, lat_str = location.split(",")
        place_lng, place_lat = float(lng_str), float(lat_str)
    except (ValueError, TypeError):
        return 0, float("inf")

    distance = distance_meters(center_point, (place_lng, place_lat))
    place["_distance"] = distance

    # 非线性衰减：500米内满分，之后快速衰减
    # 使用1.5次幂衰减曲线
    if distance <= 500:
        score = 25
    elif distance <= 2500:
        # (1 - (distance/2500)^1.5) * 25
        ratio = (distance - 500) / 2000  # 归一化到0-1
        decay = ratio**1.5
        score = 25 * (1 - decay * 0.8)  # 最低保留20%
    else:
        score = 5  # 超远距离给最低分

    return score, distance

def _calculate_scenario_match_score(
    place: Dict, keywords: str
) -> Tuple[float, str]:
    """计算场景匹配分 (满分15分)

    Returns:
        (score, matched_keyword): 场景分和匹配的关键词
    """
    source_keyword = place.get("_source_keyword", "")

    if source_keyword and source_keyword in keywords:
        return 15, source_keyword

    # 部分匹配：检查type字段
    place_type = place.get("type", "")
    keywords_list = keywords.replace("、", " ").split()

    for kw in keywords_list:
        if kw in place_type:
            return 8, kw

    return 0, ""

def _calculate_requirement_score(
    place: Dict, user_requirements: str
) -> Tuple[float, List[str], Dict[str, str]]:
    """计算需求匹配分 (满分10分) - 三层匹配算法

    三层匹配机制：
    - Layer 1: POI标签硬匹配 (高置信度 high, +4分)
    - Layer 2: 品牌特征匹配 (中置信度 medium, +2分)
    - Layer 3: 类型推断匹配 (低置信度 low, +1分)

    Returns:
        (score, matched_requirements, confidence_map):
        需求分、匹配的需求列表、置信度字典
    """
    if not user_requirements:
        return 0, [], {}

    # 需求规范化映射（将各种表达方式统一）
    requirement_aliases = {
        "停车": ["停车", "车位", "停车场", "免费停车", "方便停车", "停车方便"],
        "安静": ["安静", "环境好", "氛围", "静", "舒适", "环境安静"],
        "商务": ["商务", "会议", "办公", "谈事", "工作"],
        "交通": ["交通", "地铁", "公交", "方便", "交通便利"],
        "包间": ["包间", "私密", "独立", "包厢", "有包间"],
        "WiFi": ["wifi", "无线", "网络", "上网", "免费wifi"],
        "可以久坐": ["久坐", "可以久坐", "坐着办公", "长时间"],
        "适合儿童": ["儿童", "带娃", "亲子", "小孩", "适合儿童"],
        "24小时营业": ["24小时", "通宵", "夜间", "凌晨"],
    }

    # POI标签匹配规则（Layer 1）
    poi_match_rules = {
        "停车": {
            "check_fields": ["tag", "parking_type", "navi_poiid"],
            "match_values": ["停车", "车位", "免费停车", "parking"],
        },
        "安静": {
            "check_fields": ["tag"],
            "match_values": ["安静", "环境", "氛围", "舒适", "优雅"],
        },
        "商务": {
            "check_fields": ["tag", "type"],
            "match_values": ["商务", "会议", "办公", "商务区"],
        },
        "交通": {
            "check_fields": ["tag", "address"],
            "match_values": ["地铁", "公交", "站", "枢纽"],
        },
        "包间": {
            "check_fields": ["tag"],
            "match_values": ["包间", "包厢", "私密", "独立房间"],
        },
        "WiFi": {
            "check_fields": ["tag"],
            "match_values": ["wifi", "无线", "免费WiFi", "网络"],
        },
    }

    # 识别用户需求
    user_reqs = set()
    user_requirements_lower = user_requirements.lower()
    for req_name, aliases in requirement_aliases.items():
        for alias in aliases:
            if alias.lower() in user_requirements_lower:
                user_reqs.add(req_name)
                break

    if not user_reqs:
        return 0, [], {}

    matched = []
    confidence_map = {}  # 需求 -> 置信度 (high/medium/low)
    total_score = 0
    place_name = place.get("name", "")
    place_type = place.get("type", "")

    # ========== Layer 1: POI标签硬匹配（高置信度）==========
    for req_name in user_reqs:
        if req_name in matched:
            continue
        if req_name not in poi_match_rules:
            continue
        rule = poi_match_rules[req_name]
        for field in rule["check_fields"]:
            field_value = str(place.get(field, "")).lower()
            if any(mv.lower() in field_value for mv in rule["match_values"]):
                matched.append(req_name)
                confidence_map[req_name] = "high"
                total_score += 4  # 高置信度 +4分
                break

    # ========== Layer 2: 品牌特征匹配（中置信度）==========
    for brand, features in BRAND_FEATURES.items():
        if brand.startswith("_"):
            continue  # 跳过类型默认值
        if brand in place_name:
            for req_name in user_reqs:
                if req_name in matched:
                    continue
                score = features.get(req_name, 0)
                if score >= 0.7:  # 0.7以上视为满足
                    matched.append(req_name)
                    confidence_map[req_name] = "medium"
                    total_score += 2  # 中置信度 +2分
            break  # 只匹配第一个品牌

    # ========== Layer 3: 类型推断匹配（低置信度）==========
    for type_key, features in BRAND_FEATURES.items():
        if not type_key.startswith("_"):
            continue  # 只处理类型默认值
        type_name = type_key[1:]  # 去掉下划线前缀
        if type_name in place_type or type_name in place_name:
            for req_name in user_reqs:
                if req_name in matched:
                    continue
                score = features.get(req_name, 0)
                if score >= 0.8:  # 类型推断需要更高阈值
                    matched.append(req_name)
                    confidence_map[req_name] = "low"
                    total_score += 1  # 低置信度 +1分
            break  # 只匹配第一个类型

    return min(10, total_score), matched, confidence_map

def _apply_diversity_adjustment(places: List[Dict]) -> List[Dict]:
    """应用多样性调整

    - 同名连锁店惩罚
    - 确保价格区间多样性
    """
    # 统计店名出现次数
    name_counts = {}
    for place in places:
        name = place.get("name", "")
        # 提取品牌名（去掉括号内容和分店信息）
        brand_name = name.split("(")[0].split("（")[0]
        brand_name = brand_name.replace("店", "").replace("分店", "")
        name_counts[brand_name] = name_counts.get(brand_name, 0) + 1

    # 应用惩罚
    seen_brands = {}
    for place in places:
        name = place.get("name", "")
        brand_name = (
            name.split("(")[0].split("（")[0].replace("店", "").replace("分店", "")
        )

        if name_counts.get(brand_name, 0) > 1:
            seen_count = seen_brands.get(brand_name, 0)
            if seen_count > 0:
                # 第二家及以后的同品牌店铺扣分
                penalty = min(15, seen_count * 5)
                place["_score"] = place.get("_score", 0) - penalty
                place["_diversity_penalty"] = penalty
            seen_brands[brand_name] = seen_count + 1

    return places

def _generate_recommendation_reason(
    place: Dict,
    all_places: List[Dict],
    language: str = "zh",
) -> str:
    """生成推荐理由

    基于场所在各维度的表现生成个性化推荐理由
    """
    language = normalize_language(language)
    reasons = []

    distance = place.get("_distance", float("inf"))
    rating = place.get("_raw_rating", 0)
    review_count = place.get("_review_count", 0)
    matched_reqs = place.get("_matched_requirements", [])
    scenario = place.get("_matched_scenario", "")

    # 距离优势
    if distance < 500:
        reasons.append(
            f"Closest option, only {int(distance)}m away"
            if language == "en"
            else f"距离最近，仅{int(distance)}米"
        )
    elif distance < 800:
        reasons.append(
            f"Convenient location, about {int(distance)}m away"
            if language == "en"
            else f"位置便利，约{int(distance)}米"
        )

    # 评分优势
    if rating >= 4.5 and place.get("_has_rating"):
        reasons.append(
            f"Excellent reputation with a {rating} rating"
            if language == "en"
            else f"口碑极佳，评分{rating}"
        )
    elif rating >= 4.0 and place.get("_has_rating"):
        reasons.append(
            f"Well reviewed with a {rating} rating"
            if language == "en"
            else f"评价良好，{rating}分"
        )

    # 热度优势
    if review_count >= 500:
        reasons.append(
            f"Very popular with {review_count} reviews"
            if language == "en"
            else f"人气火爆，{review_count}条评价"
        )
    elif review_count >= 100:
        reasons.append(
            f"Popular choice with {review_count} reviews"
            if language == "en"
            else f"热门推荐，{review_count}人评价"
        )

    # 需求匹配
    if matched_reqs:
        req_labels = [
            translate_requirement_label(req, language)
            for req in matched_reqs[:2]
        ]
        req_text = (
            ", ".join(req_labels) if language == "en" else "、".join(req_labels)
        )
        reasons.append(
            f"Matches your {req_text} needs"
            if language == "en"
            else f"满足{req_text}需求"
        )

    # 场景匹配
    if scenario:
        scenario_label = translate_keyword_label(scenario, language)
        reasons.append(
            f"Fits the {scenario_label} scenario"
            if language == "en"
            else f"符合{scenario}场景"
        )

    # 如果没有明显优势，给一个通用理由
    if not reasons:
        if distance < 1500:
            reasons.append(
                "Balanced location with solid overall quality"
                if language == "en"
                else "位置适中，综合评价不错"
            )
        else:
            reasons.append(
                "A distinctive venue worth trying"
                if language == "en"
                else "特色场所，值得一试"
            )

    # 最多返回2个理由
    return " · ".join(reasons[:2]) if language == "en" else "；".join(reasons[:2])

def rank_places(
    places: List[Dict],
    center_point: Tuple[float, float],
    user_requirements: str,
    keywords: str,
    min_rating: float = 0.0,
    max_distance: int = 100000,
    price_range: str = "",
    language: str = "zh",
) -> List[Dict]:
    """V2 多维度评分排序算法

    评分维度 (满分100分):
    - 基础评分: 30分 (基于rating)
    - 热度分: 20分 (基于评论数+图片数)
    - 距离分: 25分 (非线性衰减)
    - 场景匹配: 15分
    - 需求匹配: 10分

    筛选条件:
    - min_rating: 最低评分过滤
    - max_distance: 最大距离过滤(米)
    - price_range: 价格区间过滤
    """
    language = normalize_language(language)
    logger.info(f"开始V2多维度评分，共{len(places)}个场所")

    # ========== 硬筛选阶段 ==========
    original_count = len(places)

    # 1. 评分筛选
    if min_rating > 0:
        places = [p for p in places if _extract_rating(p) >= min_rating]
        logger.info(f"评分筛选(>={min_rating}): {original_count} -> {len(places)}")

    # 2. 距离筛选
    if max_distance < 100000:
        filtered_places = []
        for p in places:
            try:
                # Amap POI uses "location" field with "lng,lat" format
                location = p.get("location", "")
                if location and "," in location:
                    lng_str, lat_str = location.split(",")
                    place_lng, place_lat = float(lng_str), float(lat_str)
                else:
                    # Fallback to separate fields
                    place_lng = float(p.get("lng", 0))
                    place_lat = float(p.get("lat", 0))
                dist = distance_meters(
                    center_point, (place_lng, place_lat)
                )
                if dist <= max_distance:
                    filtered_places.append(p)
            except (ValueError, TypeError):
                pass
        places = filtered_places
        logger.info(f"距离筛选(<={max_distance}米): 剩余{len(places)}个")

    # 3. 价格区间软筛选（无价格信息的不拦截，避免结果为空）
    if price_range:
        price_buckets = {
            "economy": (0, 50),
            "mid": (50, 100),
            "high": (100, 10**9),
        }
        price_lo, price_hi = price_buckets.get(price_range, (0, 10**9))
        price_kept = []
        for p in places:
            cost = str(((p.get("biz_ext") or {}).get("cost") or p.get("cost") or "")).strip()
            price_num = _extract_price_number(cost)
            if price_num is None or price_lo <= price_num < price_hi:
                price_kept.append(p)
        if price_kept:
            places = price_kept
            logger.info(f"价格筛选({price_range}): 剩余{len(places)}个")
        else:
            logger.warning(f"价格区间({price_range})无匹配结果，保留原始候选")

    if not places:
        logger.warning("筛选后无符合条件的场所")
        return []

    for place in places:
        # 1. 基础评分 (满分30分)
        base_score, raw_rating = _calculate_base_score(place)
        place["_raw_rating"] = raw_rating

        # 2. 热度分 (满分20分)
        popularity_score, review_count, photo_count = (
            _calculate_popularity_score(place)
        )
        place["_review_count"] = review_count
        place["_photo_count"] = photo_count

        # 3. 距离分 (满分25分) - 非线性衰减
        distance_score, distance = _calculate_distance_score_v2(
            place, center_point
        )

        # 4. 场景匹配分 (满分15分)
        scenario_score, matched_scenario = _calculate_scenario_match_score(
            place, keywords
        )
        place["_matched_scenario"] = matched_scenario

        # 5. 需求匹配分 (满分10分) - 三层匹配算法
        requirement_score, matched_reqs, confidence_map = (
            _calculate_requirement_score(place, user_requirements)
        )
        place["_matched_requirements"] = matched_reqs
        place["_requirement_confidence"] = confidence_map  # 置信度映射

        # 汇总得分
        total_score = (
            base_score
            + popularity_score
            + distance_score
            + scenario_score
            + requirement_score
        )
        place["_score"] = total_score

        # 记录评分明细用于调试
        place["_score_breakdown"] = {
            "base": round(base_score, 1),
            "popularity": round(popularity_score, 1),
            "distance": round(distance_score, 1),
            "scenario": round(scenario_score, 1),
            "requirement": round(requirement_score, 1),
        }

        logger.debug(
            f"{place.get('name')}: 总分{total_score:.1f} "
            f"(基础{base_score:.1f}+热度{popularity_score:.1f}+"
            f"距离{distance_score:.1f}+场景{scenario_score:.1f}+需求{requirement_score:.1f})"
        )

    # 初步排序
    ranked_places = sorted(places, key=lambda x: x.get("_score", 0), reverse=True)

    # 应用多样性调整（惩罚连锁店）
    ranked_places = _apply_diversity_adjustment(ranked_places)

    # 重新排序
    ranked_places = sorted(
        ranked_places, key=lambda x: x.get("_score", 0), reverse=True
    )

    # 生成推荐理由（优先使用 LLM 生成的理由，否则使用规则生成）
    for place in ranked_places:
        # 如果 LLM 智能排序已经生成了理由，优先使用
        if place.get("_llm_reason"):
            place["_recommendation_reason"] = place["_llm_reason"]
        else:
            place["_recommendation_reason"] = _generate_recommendation_reason(
                place,
                ranked_places,
                language=language,
            )

    # 对于多场景搜索，确保每个场景都有代表性
    if any(place.get("_source_keyword") for place in ranked_places):
        logger.info("应用多场景平衡策略")
        # 按场景类型分组
        by_keyword = {}
        for place in ranked_places:
            keyword = place.get("_source_keyword", "未知")
            if keyword not in by_keyword:
                by_keyword[keyword] = []
            by_keyword[keyword].append(place)

        # 从每个场景选择最佳的场所，确保多样性
        balanced_places = []
        max_per_keyword = max(
            2, 8 // len(by_keyword)
        )  # 每个场景至少2个，总共不超过8个

        for keyword, keyword_places in by_keyword.items():
            selected = keyword_places[:max_per_keyword]
            balanced_places.extend(selected)
            logger.info(f"从场景 '{keyword}' 选择了 {len(selected)} 个场所")

        # 按分数重新排序，但保持场景多样性
        balanced_places = sorted(
            balanced_places, key=lambda x: x.get("_score", 0), reverse=True
        )

        # 记录最终推荐
        for i, p in enumerate(balanced_places[:8]):
            logger.info(
                f"推荐#{i + 1}: {p.get('name')} ({p.get('_score', 0):.1f}分) - {p.get('_recommendation_reason', '')}"
            )

        return balanced_places[:8]  # 增加到8个推荐
    else:
        # 记录最终推荐
        for i, p in enumerate(ranked_places[:6]):
            logger.info(
                f"推荐#{i + 1}: {p.get('name')} ({p.get('_score', 0):.1f}分) - {p.get('_recommendation_reason', '')}"
            )

        return ranked_places[:6]  # 单场景增加到6个
