"""Optional model enhancements for ranking and travel advice."""

from html import escape
import json
from typing import Dict, List, Tuple

from app.logger import logger
from app.venue_display import normalize_language, translate_keyword_label


# LLM 智能评分（延迟导入以避免循环依赖）
_llm_instance = None


def _get_llm():
    """延迟加载 LLM 实例"""
    global _llm_instance
    if _llm_instance is None:
        try:
            from app.llm import LLM
            from app.config import config

            # 检查 API Key 是否已配置
            llm_config = config.llm.get("default", {})
            api_key = (
                getattr(llm_config, "api_key", "")
                if hasattr(llm_config, "api_key")
                else llm_config.get("api_key", "")
            )
            if not api_key:
                logger.info("LLM API Key 未配置，跳过 LLM 初始化")
                return None
            _llm_instance = LLM()
            logger.info(
                f"LLM 初始化成功，模型: {_llm_instance.model}, base_url: {_llm_instance.base_url[:30]}..."
                if _llm_instance.base_url
                else f"LLM 初始化成功，模型: {_llm_instance.model}"
            )
        except Exception as e:
            logger.warning(f"LLM 初始化失败，智能评分不可用: {e}")
    return _llm_instance


async def rerank_places(
    places: List[Dict],
    user_requirements: str,
    participant_locations: List[str],
    keywords: str,
    top_n: int = 8,
) -> List[Dict]:
    """LLM 智能评分重排序

        使用 LLM 对候选场所进行智能评分和重排序，考虑：
        - 用户需求的语义理解
        - 场所特点与需求的匹配度
        - 对各参与者的公平性
        - 场所的综合吸引力

        Args:
            places: 候选场所列表（已经过初步筛选）
            user_requirements: 用户需求文本
            participant_locations: 参与者位置列表
            keywords: 搜索关键词
            top_n: 返回的推荐数量

        Returns:
            重排序后的场所列表
        """
    llm = _get_llm()
    if not llm or len(places) == 0:
        logger.info("LLM 不可用或无候选场所，跳过智能排序")
        return places[:top_n]

    # 准备场所摘要信息
    places_summary = []
    for i, place in enumerate(places[:10]):  # 最多分析10个
        summary = {
            "id": i,
            "name": place.get("name", ""),
            "type": place.get("type", ""),
            "rating": place.get("_raw_rating", 0),
            "review_count": place.get("_review_count", 0),
            "distance": round(place.get("_distance", 0)),
            "address": place.get("address", ""),
            "rule_score": round(place.get("_score", 0), 1),
            "features": place.get("tag", "")[:100] if place.get("tag") else "",
        }
        places_summary.append(summary)

    # 构建 LLM 评分 prompt
    prompt = f"""你是一个智能会面地点推荐助手。请对以下候选场所进行评分和排序。

## 会面信息
- **参与者位置**: {", ".join(participant_locations)}
- **寻找的场所类型**: {keywords}
- **用户特殊需求**: {user_requirements or "无特殊要求"}

## 候选场所
{json.dumps(places_summary, ensure_ascii=False, indent=2)}

## 评分要求
请综合考虑以下因素：
1. **需求匹配度** (30%): 场所是否满足用户的特殊需求
2. **位置公平性** (25%): 对所有参与者是否方便（距离是否均衡）
3. **场所品质** (25%): 评分、评论数等指标
4. **特色吸引力** (20%): 场所的独特卖点

## 输出格式
请直接返回 JSON 数组，包含你推荐的场所ID（按推荐度从高到低排序），以及每个场所的推荐理由：
```json
[
  {{"id": 0, "llm_score": 85, "reason": "距离适中，环境安静，非常适合商务会谈"}},
  {{"id": 2, "llm_score": 78, "reason": "评分高，位置对双方都比较公平"}}
]
```

只返回 JSON，不要其他内容。"""

    try:
        from app.schema import Message

        response = await llm.ask(
            messages=[Message.user_message(prompt)],
            system_msgs=[
                Message.system_message(
                    "你是一个专业的地点推荐助手，请直接返回 JSON 格式的评分结果。"
                )
            ],
            stream=False,
        )

        if not response:
            logger.warning("LLM 返回空响应")
            return places[:top_n]

        # 解析 LLM 返回的 JSON
        content = (
            response.strip()
            if isinstance(response, str)
            else response.content.strip()
        )
        # 提取 JSON 部分
        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()

        llm_rankings = json.loads(content)

        # 应用 LLM 评分
        id_to_llm_result = {r["id"]: r for r in llm_rankings}
        for i, place in enumerate(places[:10]):
            if i in id_to_llm_result:
                llm_result = id_to_llm_result[i]
                place["_llm_score"] = llm_result.get("llm_score", 0)
                place["_llm_reason"] = llm_result.get("reason", "")
                # 综合得分 = 规则得分 * 0.4 + LLM 得分 * 0.6
                place["_final_score"] = (
                    place.get("_score", 0) * 0.4 + place["_llm_score"] * 0.6
                )
            else:
                place["_llm_score"] = 0
                place["_llm_reason"] = ""
                place["_final_score"] = place.get("_score", 0) * 0.4

        # 按最终得分重排序
        places_with_llm = [p for p in places[:10] if p.get("_llm_score", 0) > 0]
        places_without_llm = [p for p in places[:10] if p.get("_llm_score", 0) == 0]

        # LLM 评分的排前面
        places_with_llm.sort(key=lambda x: x.get("_final_score", 0), reverse=True)
        places_without_llm.sort(key=lambda x: x.get("_score", 0), reverse=True)

        result = places_with_llm + places_without_llm
        logger.info(f"LLM 智能排序完成，返回 {len(result[:top_n])} 个推荐")

        return result[:top_n]

    except json.JSONDecodeError as e:
        logger.warning(f"LLM 返回的 JSON 解析失败: {e}")
        return places[:top_n]
    except Exception as e:
        logger.warning(f"LLM 智能排序失败: {e}")
        return places[:top_n]

async def generate_transport_tips(
    places: List[Dict],
    center_point: Tuple[float, float],
    participant_locations: List[str],
    keywords: str,
    language: str = "zh",
) -> str:
    """LLM 动态生成交通与停车建议

        根据实际场所位置、参与者出发地和场所类型，生成个性化的交通建议。

        Args:
            places: 推荐的场所列表
            center_point: 中心点坐标
            participant_locations: 参与者位置列表
            keywords: 搜索关键词（用于判断场所类型）

        Returns:
            HTML 格式的交通停车建议
        """
    language = normalize_language(language)
    llm = _get_llm()
    if not llm:
        logger.info("LLM 不可用，使用默认交通建议")
        return default_transport_tips(keywords, language=language)

    try:
        # 构建场所信息摘要
        places_info = []
        for i, place in enumerate(places[:3]):
            places_info.append(
                {
                    "name": place.get("name", ""),
                    "address": place.get("address", ""),
                }
            )

        if language == "en":
            prompt = f"""You are a local mobility expert. Based on the information below, generate practical travel and parking suggestions.

Participants:
{chr(10).join([f"- {loc}" for loc in participant_locations])}

Venues:
{json.dumps(places_info, ensure_ascii=False)}

Midpoint: {center_point[0]:.6f}, {center_point[1]:.6f}
Venue type: {translate_keyword_label(keywords, language)}

Return exactly 3 travel and parking suggestions as a JSON array:
[{{"icon": "bx-train", "text": "Suggestion"}}]
"""
            system_prompt = (
                "You are a local mobility expert. Return only compact JSON."
            )
        else:
            prompt = f"""参与者：
{chr(10).join([f"- {loc}" for loc in participant_locations])}

推荐场所：
{json.dumps(places_info, ensure_ascii=False)}

中心点：{center_point[0]:.6f}, {center_point[1]:.6f}
场所类型：{keywords}

返回 3 条交通与停车建议，JSON 数组格式：
[{{"icon": "bx-train", "text": "建议"}}]
"""
            system_prompt = "你是本地出行专家，只返回紧凑 JSON。"

        from app.schema import Message

        response = await llm.ask(
            messages=[Message.user_message(prompt)],
            system_msgs=[Message.system_message(system_prompt)],
            stream=False,  # 使用非流式调用，更可靠
        )

        if not response:
            logger.warning("LLM 返回空响应")
            return default_transport_tips(keywords, language=language)

        # 非流式调用返回字符串，流式调用返回 Message 对象
        content = response if isinstance(response, str) else response.content
        content = content.strip()

        # 解析 JSON
        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()

        tips = json.loads(content)

        # 生成 HTML
        html_items = []
        for tip in tips[:5]:
            icon = escape(str(tip.get("icon", "bx-check")))
            text = escape(str(tip.get("text", "")))
            html_items.append(f"<li><i class='bx {icon}'></i>{text}</li>")

        logger.info(f"LLM 生成了 {len(tips)} 条交通建议")
        return "\n                        ".join(html_items)

    except Exception as e:
        logger.warning(f"LLM 生成交通建议失败: {e}")
        return default_transport_tips(keywords, language=language)

def default_transport_tips(
    keywords: str, language: str = "zh"
) -> str:
    """生成默认交通建议（兜底逻辑）"""
    language = normalize_language(language)
    if language == "en":
        return """<li><i class='bx bx-check'></i>Use Google Maps or Apple Maps for turn-by-turn directions</li>
                        <li><i class='bx bx-check'></i>Leave about 30 minutes earlier during peak hours</li>
                        <li><i class='bx bx-check'></i>Some venues may offer parking, so it is worth confirming in advance</li>
                        <li><i class='bx bx-check'></i>If using public transit, check nearby metro and bus stops first</li>"""
    return """<li><i class='bx bx-check'></i>建议使用高德地图或百度地图导航到目的地</li>
                        <li><i class='bx bx-check'></i>高峰时段建议提前30分钟出发</li>
                        <li><i class='bx bx-check'></i>部分场所可能提供停车服务，建议提前确认</li>
                        <li><i class='bx bx-check'></i>如使用公共交通，可查询附近地铁站或公交站</li>"""
