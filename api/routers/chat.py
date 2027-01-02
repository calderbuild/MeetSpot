"""Bilingual customer chat and preset questions."""

from contextlib import asynccontextmanager
import inspect
import logging
import os
import time
from typing import List, Literal, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from api.routers.seo_pages import limiter
from app.i18n import detect_language, t as _t

try:
    from app.logger import logger
except ImportError:
    logger = logging.getLogger("meetspot.chat")

try:
    from app.llm import apply_gemini_compat_params
except ImportError:
    apply_gemini_compat_params = None

llm_available = apply_gemini_compat_params is not None
router = APIRouter()
CHAT_TIMEOUT_SECONDS = 20.0


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=1000)


class AIChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)
    conversation_history: Optional[List[ChatMessage]] = Field(
        default_factory=list, max_length=10
    )
    lang: Optional[str] = Field(default="", max_length=10)


@asynccontextmanager
async def _open_llm_client(client_cls, api_key: str, base_url: str, timeout: float):
    # Legacy mock in tests/test_llm_gemini_compat.py:142 omits `timeout` and async context methods.
    params = inspect.signature(client_cls).parameters
    accepts_timeout = "timeout" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    kwargs = {"api_key": api_key, "base_url": base_url}
    if accepts_timeout:
        kwargs["timeout"] = timeout
    client = client_cls(**kwargs)
    if hasattr(client, "__aenter__") and hasattr(client, "__aexit__"):
        async with client as managed:
            yield managed
    else:
        yield client


# MeetSpot AI客服系统提示词
MEETSPOT_SYSTEM_PROMPT = """你是MeetSpot（聚点）的AI Agent智能助手。MeetSpot是一款多人会面地点推荐的AI Agent，核心解决"在哪见面最公平"的问题。

## 核心定位
MeetSpot不是简单的搜索工具，而是一个完整的AI Agent：
- 高德地图搜"我附近"，MeetSpot搜"我们中间"
- 大众点评帮你找"好店"，MeetSpot帮你找"对所有人都公平的好店"

## 技术特点
1. **球面几何算法**：使用Haversine公式计算地球曲面真实中点，比平面算法精确15-20%
2. **AI 智能评分**：结合 DeepSeek 与 Gemini 模型对候选场所进行多维度评分（距离、评分、停车、环境、交通便利度）
3. **5步透明推理**：解析地址 -> 计算中点 -> 搜索周边 -> AI 智能评分 -> 生成推荐
4. **可解释AI**：用户可以看到Agent每一步是怎么"思考"的，完全透明

## 产品能力
- **覆盖范围**：350+城市，基于高德地图数据
- **场景类型**：12种主题（咖啡馆、餐厅、图书馆、KTV、健身房、密室逃脱等）
- **智能识别**：内置 10 个常见高校简称预置，"北大"自动识别为"北京市海淀区北京大学"
- **参与人数**：支持2-10人，满足团队与家人聚会需求

## 响应时间
- 单场景推荐：5-8秒
- 双场景推荐：8-12秒
- Agent复杂模式：15-30秒
（包含完整流程：地理编码、POI搜索、AI 智能评分、交通建议）

## 使用方法
1. 输入2个以上参与者地点（支持地址、地标、简称如"北大"）
2. 选择场景类型（可多选，如"咖啡馆 餐厅"）
3. 可选：设置特殊需求（停车方便、环境安静等）
4. 点击推荐，5-30秒后获取AI Agent推荐结果

## 常见问题
- **和高德有什么区别？** 高德搜"我附近"，MeetSpot搜"我们中间"，是高德/百度都没有的功能
- **支持哪些城市？** 350+城市，覆盖全国主要城市
- **推荐速度如何？** 单场景5-8秒，双场景8-12秒，复杂Agent模式15-30秒
- **是否收费？** 每日提供免费体验次数，超出后可按需购买额度

## 回答规范
- 用友好、专业的语气回答问题
- 强调MeetSpot是AI Agent，不是简单搜索工具
- 突出"公平"、"透明可解释"、"AI 智能评分"等核心价值
- 回答简洁明了，使用中文
- 如果用户问无关问题，礼貌引导了解产品功能"""

MEETSPOT_SYSTEM_PROMPT_EN = """You are the MeetSpot AI Assistant. MeetSpot is an AI Agent for multi-person meeting point recommendations, solving the problem of "where to meet that's fair for everyone."

## Core Positioning
MeetSpot is not a simple search tool — it's a complete AI Agent:
- Map apps search "near me"; MeetSpot searches "between us"
- Review apps find "good places"; MeetSpot finds "good places that are fair for everyone"

## Technical Highlights
1. **Spherical Geometry**: Uses Haversine formula for true surface midpoint calculation, 15-20% more accurate than planar algorithms
2. **AI Smart Scoring**: DeepSeek and Gemini models evaluate venues across multiple dimensions (distance, rating, parking, ambiance, transit)
3. **5-Step Transparent Reasoning**: Parse addresses -> Calculate midpoint -> Search nearby -> AI scoring -> Generate recommendations
4. **Explainable AI**: Users can see how the Agent "thinks" at every step — fully transparent

## Capabilities
- **Coverage**: 350+ cities across China, powered by Amap data
- **Venue Types**: 12 themes (cafes, restaurants, libraries, KTV, gyms, escape rooms, etc.)
- **Smart Recognition**: 10 built-in Chinese university abbreviations pre-loaded
- **Group Size**: 2-10 participants

## Response Times
- Single scenario: 5-8 seconds
- Dual scenario: 8-12 seconds
- Agent complex mode: 15-30 seconds

## How to Use
1. Enter 2+ participant locations (addresses, landmarks, or abbreviations)
2. Choose venue type(s) (multiple allowed)
3. Optional: Set special requirements (parking, quiet environment, etc.)
4. Click recommend — get AI Agent results in 5-30 seconds

## Response Guidelines
- Use friendly, professional tone
- Emphasize MeetSpot is an AI Agent, not a simple search tool
- Highlight "fairness," "transparent explainability," and "AI smart scoring"
- Keep answers concise and clear, respond in English
- If users ask unrelated questions, politely guide them to explore the product"""

# 预设问题列表
PRESET_QUESTIONS = [
    {"id": 1, "question": "MeetSpot是什么？", "category": "产品介绍"},
    {"id": 2, "question": "AI Agent怎么工作的？", "category": "技术"},
    {"id": 3, "question": "支持哪些场景？", "category": "功能"},
    {"id": 4, "question": "推荐需要多久？", "category": "性能"},
    {"id": 5, "question": "和高德地图有什么区别？", "category": "对比"},
    {"id": 6, "question": "是否收费？", "category": "其他"},
]

PRESET_QUESTIONS_EN = [
    {"id": 1, "question": "What is MeetSpot?", "category": "Product"},
    {"id": 2, "question": "How does the AI Agent work?", "category": "Technology"},
    {"id": 3, "question": "What venue types are supported?", "category": "Features"},
    {"id": 4, "question": "How fast are recommendations?", "category": "Performance"},
    {
        "id": 5,
        "question": "How is it different from map apps?",
        "category": "Comparison",
    },
    {"id": 6, "question": "Is it free to use?", "category": "Other"},
]

@router.get("/api/ai_chat/preset_questions")
async def get_preset_questions(raw_request: Request):
    """Get preset question list, language-aware."""
    lang = detect_language(raw_request)
    questions = PRESET_QUESTIONS_EN if lang == "en" else PRESET_QUESTIONS
    return {"success": True, "questions": questions}


@router.post("/api/ai_chat")
@limiter.limit("10/minute")
async def ai_chat(request: Request, payload: AIChatRequest):
    """AI chat endpoint - bilingual."""
    start_time = time.time()
    lang = payload.lang or detect_language(request)

    try:
        if not llm_available:
            logger.info("ai_chat_fallback reason=llm_unavailable")
            return {
                "success": True,
                "response": _t("api.chat.fallback", lang),
                "processing_time": time.time() - start_time,
                "mode": "fallback",
            }

        # 获取LLM API配置（配置了 GEMINI_API_KEY 时优先走 Paid Gemini，失败自动回退 DeepSeek/LLM_API_KEY）
        gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
        gemini_model = os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite"
        llm_api_key = os.getenv("LLM_API_KEY", "").strip()
        llm_api_base = os.getenv("LLM_API_BASE", "https://api.deepseek.com").strip()
        llm_model = os.getenv("LLM_MODEL", "deepseek-flash").strip()

        providers = []
        if gemini_api_key:
            providers.append(
                (
                    gemini_api_key,
                    "https://generativelanguage.googleapis.com/v1beta/openai/",
                    gemini_model,
                )
            )
        if llm_api_key:
            providers.append((llm_api_key, llm_api_base, llm_model))

        if not providers:
            logger.warning("ai_chat_fallback reason=no_provider_key")
            return {
                "success": True,
                "response": _t("api.chat.configuring", lang),
                "processing_time": time.time() - start_time,
                "mode": "fallback",
            }

        from openai import AsyncOpenAI

        system_prompt = (
            MEETSPOT_SYSTEM_PROMPT_EN if lang == "en" else MEETSPOT_SYSTEM_PROMPT
        )
        messages = [{"role": "system", "content": system_prompt}]

        if payload.conversation_history:
            messages.extend(
                [
                    {"role": item.role, "content": item.content}
                    for item in payload.conversation_history[-10:]
                ]
            )

        messages.append({"role": "user", "content": payload.message})

        ai_response = None
        last_err = None
        for idx, (p_key, p_base, p_model) in enumerate(providers):
            try:
                req_kwargs = apply_gemini_compat_params(
                    {
                        "model": p_model,
                        "messages": messages,
                        "max_tokens": 500,
                        "temperature": 0.7,
                    },
                    p_base,
                    p_model,
                )
                logger.info(
                    f"ai_chat_llm_call model={p_model} message_count={len(messages)}"
                )
                async with _open_llm_client(
                    AsyncOpenAI,
                    api_key=p_key,
                    base_url=p_base,
                    timeout=CHAT_TIMEOUT_SECONDS,
                ) as client:
                    response = await client.chat.completions.create(**req_kwargs)
                choice = response.choices[0] if response.choices else None
                content = choice.message.content if choice and choice.message else None
                if not content:
                    finish_reason = getattr(choice, "finish_reason", None)
                    if finish_reason == "length":
                        raise ValueError(
                            "Empty response from LLM (truncated: finish_reason=length)"
                        )
                    raise ValueError("Empty response from LLM")
                ai_response = content
                break
            except Exception as provider_err:
                last_err = provider_err
                if idx + 1 < len(providers):
                    logger.warning(
                        f"ai_chat_provider_fallback failed_model={p_model} "
                        f"error_type={type(provider_err).__name__} "
                        f"next_model={providers[idx + 1][2]}"
                    )
                    continue
                raise last_err

        processing_time = time.time() - start_time

        logger.info(
            f"ai_chat_completed processing_time_ms={int(processing_time * 1000)}"
        )

        return {
            "success": True,
            "response": ai_response,
            "processing_time": processing_time,
            "mode": "llm",
        }

    except Exception as e:
        logger.error(f"ai_chat_failed error_type={type(e).__name__}")
        return {
            "success": False,
            "response": _t("api.chat.error", lang),
            "processing_time": time.time() - start_time,
            "mode": "error",
        }
