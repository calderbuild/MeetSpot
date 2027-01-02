"""Recommendation request contracts and automatic mode selection."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field, conint, constr


class LocationRequest(BaseModel):
    locations: List[constr(min_length=1, max_length=200)] = Field(
        ..., min_length=2, max_length=10
    )
    venue_types: Optional[List[constr(max_length=100)]] = Field(
        default_factory=lambda: ["咖啡馆"], max_length=10
    )
    user_requirements: Optional[str] = Field(default="", max_length=500)


class LocationCoord(BaseModel):
    """预解析的地址坐标信息（来自前端 Autocomplete 选择）"""

    name: str = Field(..., max_length=200)  # 用户选择的地点名称
    address: str = Field(..., max_length=300)  # 完整地址
    lng: float = Field(..., ge=-180.0, le=180.0)  # 经度
    lat: float = Field(..., ge=-90.0, le=90.0)  # 纬度
    city: Optional[str] = Field(default="", max_length=100)  # 城市名


class MeetSpotRequest(BaseModel):
    locations: List[constr(min_length=1, max_length=200)] = Field(
        ..., min_length=2, max_length=10
    )
    keywords: Optional[str] = Field(default="咖啡馆", max_length=100)
    place_type: Optional[str] = Field(default="", max_length=100)
    user_requirements: Optional[str] = Field(default="", max_length=500)
    # 筛选条件
    min_rating: Optional[float] = Field(default=0.0, ge=0.0, le=5.0)  # 最低评分 (0-5)
    max_distance: Optional[int] = Field(default=100000, gt=0, le=500000)  # 最大距离 (米)
    price_range: Optional[str] = Field(default="", max_length=20)  # 价格区间: economy/mid/high
    # 预解析坐标（可选，由前端 Autocomplete 提供）
    location_coords: Optional[List[LocationCoord]] = Field(default=None, max_length=10)
    language: Optional[str] = Field(default="", max_length=10)
    # 每人最大可接受通勤分钟数（可选，与 locations 平行索引；元素为 None 表示该参与者不设限）。
    # 目前仅 Google 路径（language="en"）生效，未提供时行为与之前完全一致
    commute_budgets: Optional[List[Optional[conint(ge=1, le=180)]]] = Field(
        default=None, max_length=10
    )
    transport_mode: Optional[
        Literal["TRANSIT", "DRIVE", "WALK", "BICYCLE", "TWO_WHEELER"]
    ] = "TRANSIT"  # Routes API travelMode
    # 每人口味（可选，与 locations 平行索引，如 "Taylor Swift, Barbie"）。用 Qloo 按最不满意的人
    # 给场所排序；仅 Google 路径（language="en"）且配置了 QLOO_API_KEY 时生效
    # 每人一项、每项 200 字以内（与前端 maxlength / 10 个地点上限一致），限制打到 Qloo 的请求数
    tastes: Optional[List[constr(max_length=200)]] = Field(default=None, max_length=10)


def assess_request_complexity(request: MeetSpotRequest, *, agent_available: bool) -> dict:
    """评估请求复杂度，决定使用哪种模式

    Returns:
        dict: {
            "use_agent": bool,  # 是否使用Agent模式
            "complexity_score": int,  # 复杂度分数 (0-100)
            "reasons": list,  # 判断原因
            "mode_name": str  # 模式名称（用于日志）
        }
    """
    score = 0
    reasons = []

    # 1. 地点数量 (权重: 30分)
    location_count = len(request.locations)
    if location_count >= 4:
        score += 30
        reasons.append(f"{location_count}个地点，需要复杂的中心点计算")
    elif location_count >= 3:
        score += 15
        reasons.append(f"{location_count}个地点")

    # 2. 场所类型数量 (权重: 25分)
    keywords = request.keywords or ""
    keyword_count = len(keywords.split()) if keywords else 0
    if keyword_count >= 3:
        score += 25
        reasons.append(f"{keyword_count}种场所类型，需要智能平衡")
    elif keyword_count >= 2:
        score += 12
        reasons.append(f"{keyword_count}种场所类型")

    # 3. 特殊需求复杂度 (权重: 25分)
    requirements = request.user_requirements or ""
    if requirements:
        req_keywords = [
            "商务",
            "安静",
            "停车",
            "Wi-Fi",
            "包间",
            "儿童",
            "24小时",
            "久坐",
        ]
        matched_reqs = sum(1 for kw in req_keywords if kw in requirements)
        if matched_reqs >= 3:
            score += 25
            reasons.append(f"{matched_reqs}个特殊需求，需要综合权衡")
        elif matched_reqs >= 2:
            score += 15
            reasons.append(f"{matched_reqs}个特殊需求")
        elif len(requirements) > 50:
            score += 20
            reasons.append("详细的自定义需求描述")

    # 4. 筛选条件 (权重: 20分)
    has_filters = False
    if request.min_rating and request.min_rating > 0:
        has_filters = True
        score += 5
    if request.max_distance and request.max_distance < 10000:
        has_filters = True
        score += 5
    if request.price_range:
        has_filters = True
        score += 5
    if has_filters:
        reasons.append("有精确筛选条件")

    # 决定模式 (阈值: 40分)
    use_agent = score >= 40 and agent_available

    # 带口味的请求走规则路径：口味公平排序和结果页都在 CafeRecommender 里，自动路由的 agent 不渲染它们
    if any((t or "").strip() for t in (request.tastes or [])):
        use_agent = False
        reasons.append("包含口味偏好，使用 Qloo 口味公平排序")

    # 如果Agent不可用，降级到规则模式
    if score >= 40 and not agent_available:
        reasons.append("Agent模块不可用，使用增强规则模式")

    mode_name = "Agent智能模式" if use_agent else "快速规则模式"

    return {
        "use_agent": use_agent,
        "complexity_score": min(score, 100),
        "reasons": reasons,
        "mode_name": mode_name,
    }
