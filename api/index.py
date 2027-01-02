import sys
import os
import re
import time
import asyncio
import inspect
import weakref
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import List

import httpx

# 并发控制：防止OOM，保证每个请求都能完成
MAX_CONCURRENT_REQUESTS = 3  # 最大同时处理请求数
AGENT_TIMEOUT = 15  # 秒，给规则模式回退预留时间
REQUEST_TIMEOUT_SECONDS = 40  # 外层总超时 = Agent 超时 + 规则回退余量
_loop_semaphores: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _get_request_semaphore() -> asyncio.Semaphore:
    """Lazily bind the concurrency semaphore to the current running event loop."""
    loop = asyncio.get_running_loop()
    sem = _loop_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        _loop_semaphores[loop] = sem
    return sem


# 添加项目根目录到 Python 路径
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Load environment variables from .env file
from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

# WhiteNoise将通过StaticFiles中间件集成，不需要ASGI↔WSGI转换
from api import quota
from api.limiter import limiter
from api.recommendations import LocationRequest, MeetSpotRequest, assess_request_complexity
from api.routers import auth, chat, payment, seo_pages
from app.map_config import amap_browser_config, amap_security_js_code
from app.payment import revenuecat
from app.i18n import detect_language, t as _t

# 导入应用模块
try:
    from app.config import config
    from app.tool.meetspot_recommender import CafeRecommender
    from app.logger import logger
    from app.db.database import init_db

    print("✅ 成功导入所有必要模块")
    config_available = True
except ImportError as e:
    print(f"⚠️ 导入模块警告: {e}")
    config = None
    config_available = False
    # 创建 fallback logger（当 app.logger 导入失败时）
    import logging

    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger("meetspot")

    # Fallback for init_db
    async def init_db():
        logger.warning("Database module not available, skipping init")


# 导入 Agent 模块。Agent 模式下复杂请求走 ReAct 工具链，
# 执行超时或失败时自动降级到规则模式，不影响主流程。
agent_available = False
try:
    from app.agent import create_meetspot_agent

    agent_available = True
except ImportError as e:
    print(f"Agent 模块导入失败，Agent 模式不可用: {e}")


if not chat.llm_available:
    # app.llm 导入失败时的最小化配置类
    class MinimalConfig:
        class AMapSettings:
            def __init__(self, api_key):
                self.api_key = api_key

        class GoogleMapsSettings:
            def __init__(self, api_key):
                self.api_key = api_key

        def __init__(self):
            amap_key = os.getenv("AMAP_API_KEY", "")
            if amap_key:
                self.amap = self.AMapSettings(amap_key)
            else:
                self.amap = None
            google_key = os.getenv("GOOGLE_MAPS_API_KEY", "")
            if google_key:
                self.google_maps = self.GoogleMapsSettings(google_key)
            else:
                self.google_maps = None

    if os.getenv("AMAP_API_KEY"):
        config = MinimalConfig()
        config_available = True
        print("✅ 创建最小化配置（仅高德地图）")
    else:
        print("❌ 未找到AMAP_API_KEY环境变量")

# 完整配置不可用时的最小化推荐器
if not config_available and os.getenv("AMAP_API_KEY"):
    try:
        # 创建最小化推荐器
        from types import SimpleNamespace
        from app.result_files import write_result_page

        class MinimalCafeRecommender:
            """最小化推荐器，完整配置不可用时的降级路径"""

            def __init__(self):
                self.api_key = os.getenv("AMAP_API_KEY")
                self.base_url = "https://restapi.amap.com/v3"

            async def execute(
                self, locations, keywords="咖啡馆", place_type="", user_requirements=""
            ):
                """执行推荐"""
                try:
                    # 简化的推荐逻辑
                    result_html = await self._generate_recommendations(
                        locations, keywords, user_requirements
                    )

                    html_path = await asyncio.to_thread(
                        write_result_page, result_html, keep_previous=50
                    )
                    html_filename = os.path.basename(html_path)

                    # 返回结果对象
                    return SimpleNamespace(
                        output=f"生成的推荐页面：{html_path}\nHTML页面: {html_filename}",
                        html_url=f"/{html_path}",
                    )

                except Exception as e:
                    logger.error(f"minimal_recommender_failed error_type={type(e).__name__}")
                    return SimpleNamespace(output="推荐失败，请稍后重试", html_url=None)

            async def _generate_recommendations(
                self, locations, keywords, user_requirements
            ):
                """生成推荐HTML"""
                # 所有文本参数在进入 HTML 时统一转义。
                locations = [escape(location) for location in locations]
                keywords = escape(keywords)
                user_requirements = escape(user_requirements or "")
                html_content = f"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>MeetSpot 推荐结果</title>
    <style>
        body {{ font-family: 'Microsoft YaHei', sans-serif; margin: 20px; }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 20px; border-radius: 10px; }}
        .locations {{ margin: 20px 0; padding: 15px; background: #f8f9fa; border-radius: 8px; }}
        .result {{ margin: 10px 0; padding: 15px; border: 1px solid #ddd; border-radius: 8px; }}
    </style>
</head>
<body>
    <div class="header">
        <h1>🎯 MeetSpot 推荐结果</h1>
        <p>为您推荐最佳会面地点</p>
    </div>

    <div class="locations">
        <h3>📍 您的位置信息</h3>
        <p><strong>位置:</strong> {", ".join(locations)}</p>
        <p><strong>需求:</strong> {keywords}</p>
        {f"<p><strong>特殊要求:</strong> {user_requirements}</p>" if user_requirements else ""}
    </div>

    <div class="result">
        <h3>💡 推荐建议</h3>
        <p>服务当前以精简模式运行，推荐功能已简化。建议您:</p>
        <ul>
            <li>选择位置中心点附近的{keywords}</li>
            <li>考虑交通便利性和停车条件</li>
            <li>选择环境舒适、适合交流的场所</li>
        </ul>
    </div>

    <div class="result">
        <h3>⚠️ 注意事项</h3>
        <p>当前运行在简化模式下。如需完整功能，请在本地环境运行或配置完整的环境变量。</p>
    </div>
</body>
</html>
                """
                return html_content

        CafeRecommender = MinimalCafeRecommender
        print("✅ 创建最小化推荐器")

    except Exception as e:
        print(f"❌ 创建最小化推荐器失败: {e}")
        CafeRecommender = None


# 环境变量配置
AMAP_API_KEY = os.getenv("AMAP_API_KEY", "")

# Google Maps 国际场景（/en/ 路径下使用）
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")

PROD_DEFAULT_CORS_ORIGIN = "https://meetspot-irq2.onrender.com"
DEFAULT_CORS_ORIGINS: List[str] = [
    PROD_DEFAULT_CORS_ORIGIN,
    "https://calderbuilder.com",
    "https://calderbuild.github.io",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]


def _is_prod_env() -> bool:
    return bool(os.getenv("RENDER") or os.getenv("RAILWAY_ENVIRONMENT"))


def _has_map_api_key(lang: str) -> bool:
    amap_key = (
        config.amap.api_key
        if config and getattr(config, "amap", None)
        else AMAP_API_KEY
    )
    google_key = (
        config.google_maps.api_key
        if config and getattr(config, "google_maps", None)
        else GOOGLE_MAPS_API_KEY
    )
    if lang == "en":
        return bool(google_key or amap_key)
    return bool(amap_key)


def _create_agent_for_lang(lang: str):
    # Legacy mock in tests/test_agent_mode.py passes a 0-arg lambda.
    params = inspect.signature(create_meetspot_agent).parameters
    accepts_lang = any(
        p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.VAR_POSITIONAL,
        )
        for p in params.values()
    )
    return create_meetspot_agent(lang) if accepts_lang else create_meetspot_agent()


def _parse_cors_origins(raw_value: str | None) -> List[str]:
    if not raw_value or not raw_value.strip():
        return list(DEFAULT_CORS_ORIGINS)
    origins = [origin.strip() for origin in raw_value.split(",") if origin.strip()]
    return origins or list(DEFAULT_CORS_ORIGINS)


def _resolve_cors_origins() -> tuple[List[str], bool]:
    raw_value = os.getenv("CORS_ALLOW_ORIGINS")
    if _is_prod_env():
        if not raw_value or not raw_value.strip():
            return [PROD_DEFAULT_CORS_ORIGIN], False
        origins = _parse_cors_origins(raw_value)
        explicit = [origin for origin in origins if origin != "*"]
        if not explicit:
            return [PROD_DEFAULT_CORS_ORIGIN], False
        return explicit, False
    origins = _parse_cors_origins(raw_value)
    allow_all = "*" in origins
    return (["*"] if allow_all else origins), allow_all


def _quota_exceeded_response(
    used_today: int, start_time: float, lang: str = "zh"
) -> dict:
    return {
        "success": False,
        "need_payment": True,
        "message": _t("api.error.quota_exceeded", lang),
        "free_used": used_today,
        "free_limit": quota.FREE_DAILY_LIMIT,
        "processing_time": time.time() - start_time,
    }


# 配置CORS（生产环境锁定精确来源，默认仅允许白名单源，禁止 "*" + credentials 组合）
cors_origins, cors_allow_all = _resolve_cors_origins()
ENABLE_API_DOCS = os.getenv("ENABLE_API_DOCS", "false").strip().lower() == "true"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """确保MVP所需的数据库表已创建，并检查生产CORS配置。"""
    if _is_prod_env() and cors_allow_all:
        logger.warning("CORS_ALLOW_ORIGINS is wildcard '*' in production environment")
    try:
        await init_db()
        logger.info("database_initialized")
    except Exception as e:
        logger.error(f"database_init_failed error_type={type(e).__name__}")
        raise
    yield


# 创建 FastAPI 应用（默认关闭公开 OpenAPI 文档端点，仅 ENABLE_API_DOCS=true 开启）
app = FastAPI(
    title="MeetSpot",
    description="MeetSpot会面点推荐服务 - 完整功能版",
    version="1.0.0",
    docs_url="/docs" if ENABLE_API_DOCS else None,
    redoc_url="/redoc" if ENABLE_API_DOCS else None,
    openapi_url="/openapi.json" if ENABLE_API_DOCS else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if cors_allow_all else cors_origins,
    allow_credentials=not cors_allow_all,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Attach baseline HTTP security headers without clobbering route-specific headers."""
    response = await call_next(request)
    response.headers.setdefault(
        "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
    )
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    response.headers.setdefault(
        "Content-Security-Policy-Report-Only",
        "default-src 'self'; img-src 'self' data: https:; "
        "style-src 'self' 'unsafe-inline' https:; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' https:; "
        "connect-src 'self' https:; font-src 'self' data: https:; "
        "frame-ancestors 'self'; object-src 'none'; base-uri 'self'",
    )
    return response


# 缓存中间件 - 为静态资源添加 Cache-Control 头
@app.middleware("http")
async def add_cache_headers(request: Request, call_next):
    """Add Cache-Control headers for static assets to improve performance."""
    response = await call_next(request)
    path = request.url.path

    # 静态资源缓存 1 天。文件名不带内容哈希，不能标 immutable，否则部署后回访用户拿旧 CSS/JS；过期后靠 etag 304 重新验证
    if any(path.endswith(ext) for ext in [".css", ".js", ".woff2", ".woff", ".ttf"]):
        response.headers["Cache-Control"] = "public, max-age=86400"
    # 图片缓存 (30 days)
    elif any(
        path.endswith(ext)
        for ext in [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico"]
    ):
        response.headers["Cache-Control"] = "public, max-age=2592000"
    # HTML 页面短期缓存 (10 minutes, revalidate)
    elif (
        path.endswith(".html")
        or path == "/"
        or path in ["/about", "/faq", "/how-it-works"]
    ):
        response.headers["Cache-Control"] = (
            "public, max-age=600, stale-while-revalidate=86400"
        )
        if path == "/":
            # / 的语言由 lang cookie 决定
            vary = response.headers.get("Vary")
            response.headers["Vary"] = f"{vary}, Cookie" if vary else "Cookie"
    # sitemap/robots - long cache with stale-while-revalidate for Render cold starts
    # This ensures CDN can serve cached content when origin is cold (fixes GSC "Couldn't fetch")
    elif path in ["/sitemap.xml", "/robots.txt"]:
        response.headers["Cache-Control"] = (
            "public, max-age=86400, stale-while-revalidate=604800"
        )

    return response


async def _rate_limit_handler(request: Request, exc: RateLimitExceeded):
    """Global rate limit handler."""
    lang = detect_language(request)
    return JSONResponse(
        status_code=429,
        content={"detail": _t("api.error.rate_limit", lang)},
    )


app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_handler)

_NOT_FOUND_HTML = """<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>404 - MeetSpot</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 16px;color:#1f2937}}a{{color:#0f766e}}</style>
</head><body><h1>404</h1><p>{msg}</p><p><a href="{home}">{home_label}</a> · <a href="/public/meetspot_finder.html">{finder_label}</a></p></body></html>"""


async def _not_found_handler(request: Request, exc: StarletteHTTPException):
    """浏览器访问不存在的页面返回 HTML 404，API 和其他客户端保持 JSON。"""
    wants_html = "text/html" in request.headers.get("accept", "")
    if exc.status_code != 404 or not wants_html or request.url.path.startswith("/api/"):
        return await http_exception_handler(request, exc)
    zh = detect_language(request) == "zh"
    html = _NOT_FOUND_HTML.format(
        lang="zh-CN" if zh else "en",
        msg="页面不存在。" if zh else "This page does not exist.",
        home="/zh/" if zh else "/en/",
        home_label="返回首页" if zh else "Home",
        finder_label="开始找聚会地点" if zh else "Find a meeting spot",
    )
    return HTMLResponse(html, status_code=404)


app.add_exception_handler(StarletteHTTPException, _not_found_handler)
app.add_middleware(SlowAPIMiddleware)


# HEAD 请求兼容中间件 - Googlebot 等爬虫使用 HEAD 检查页面状态
@app.middleware("http")
async def head_method_support(request: Request, call_next):
    """Convert HEAD requests to GET internally, then strip the body."""
    if request.method == "HEAD":
        request.scope["method"] = "GET"
        response = await call_next(request)
        # Return headers only, no body (per HTTP spec for HEAD)
        from starlette.responses import Response as StarletteResponse

        return StarletteResponse(
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
        )
    return await call_next(request)


# 挂载静态文件（移除宽泛的 /workspace 与 /docs-static 目录暴露）
try:
    js_src_dir = os.path.join("workspace", "js_src")
    os.makedirs(js_src_dir, exist_ok=True)

    if os.path.exists("public"):
        app.mount("/public", StaticFiles(directory="public"), name="public")
        logger.info("mounted_static_public")

    if os.path.exists("static"):
        app.mount("/static", StaticFiles(directory="static"), name="static")
        logger.info("mounted_static_assets")

    if os.path.exists("locales"):
        app.mount("/locales", StaticFiles(directory="locales"), name="locales")
        logger.info("mounted_static_locales")
except Exception as e:
    logger.warning(f"static_mount_failed error_type={type(e).__name__}")

# Accept both legacy 8-char and hardened 32-char uuid4 hex suffixes while blocking arbitrary files.
_RESULT_FILENAME_RE = re.compile(
    r"^place_recommendation_\d{14}_(?:[0-9a-f]{8}|[0-9a-f]{32})\.html$"
)


@app.get("/workspace/js_src/{filename}", include_in_schema=False)
async def serve_generated_result_page(filename: str):
    """仅允许访问生成的推荐结果页，阻断目录穿越与任意 workspace 文件读取。"""
    if not _RESULT_FILENAME_RE.fullmatch(filename):
        raise HTTPException(status_code=404, detail="Not Found")
    base_dir = Path("workspace/js_src").resolve()
    target = (base_dir / filename).resolve()
    if target.parent != base_dir or not target.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(target, media_type="text/html; charset=utf-8")


app.include_router(auth.router)
app.include_router(payment.router)
app.include_router(seo_pages.router)
app.include_router(chat.router)


@app.get("/health")
async def health_check():
    """健康检查和配置状态"""
    return {
        "status": "healthy",
        "timestamp": time.time(),
        "config": {
            "amap_configured": bool(
                AMAP_API_KEY
                or (
                    config
                    and hasattr(config, "amap")
                    and config.amap
                    and getattr(config.amap, "api_key", "")
                )
            ),
            "full_features": config_available,
            "minimal_mode": not config_available and bool(AMAP_API_KEY),
        },
    }


@app.api_route("/google48ac1a797739b7b0.html", methods=["GET", "HEAD"])
async def google_verification():
    """返回Google Search Console验证文件（支持GET和HEAD请求）"""
    google_file = "public/google48ac1a797739b7b0.html"
    if os.path.exists(google_file):
        response = FileResponse(
            google_file,
            media_type="text/html",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
        return response
    # 如果文件不存在，返回404
    raise HTTPException(status_code=404, detail="Google verification file not found")


@app.api_route("/BingSiteAuth.xml", methods=["GET", "HEAD"])
async def bing_verification():
    """返回Bing站点验证文件（支持GET和HEAD请求）"""
    bing_file = "public/BingSiteAuth.xml"
    if os.path.exists(bing_file):
        response = FileResponse(
            bing_file,
            media_type="application/xml",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
        return response
    # 如果文件不存在，返回404
    raise HTTPException(status_code=404, detail="Bing verification file not found")


# sitemap.xml 和 robots.txt 由 seo_pages.router 动态生成（含城市页）


@app.api_route("/favicon.ico", methods=["GET", "HEAD"])
async def favicon_ico():
    """返回网站图标（支持GET和HEAD请求）"""
    # 优先返回SVG favicon（现代浏览器支持）
    svg_file = "public/favicon.svg"
    if os.path.exists(svg_file):
        return FileResponse(
            svg_file,
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "Content-Type": "image/svg+xml",
            },
        )
    raise HTTPException(status_code=404, detail="Favicon not found")


@app.api_route("/favicon.svg", methods=["GET", "HEAD"])
async def favicon_svg():
    """返回SVG网站图标（支持GET和HEAD请求）"""
    svg_file = "public/favicon.svg"
    if os.path.exists(svg_file):
        return FileResponse(
            svg_file,
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "Content-Type": "image/svg+xml",
            },
        )
    raise HTTPException(status_code=404, detail="Favicon not found")


@app.get("/config")
async def get_config():
    """获取当前配置状态（不暴露敏感信息）"""
    amap_key = ""
    if config:
        amap_key = config.amap.api_key
    else:
        amap_key = AMAP_API_KEY

    return {
        "amap_api_key_configured": bool(amap_key),
        "amap_api_key_length": len(amap_key) if amap_key else 0,
        "config_loaded": bool(config),
        "full_features_available": bool(config),
    }


# ==================== 会面点推荐接口 ====================


async def _run_with_admission(
    request: MeetSpotRequest,
    raw_request: Request | None,
    lang: str,
    start_time: float,
    work_coro_factory,
):
    """Apply fail-closed quota/Pro checks, per-loop concurrency limit, and request timeout."""
    client_ip = quota.client_ip(raw_request) if raw_request else None

    # macOS app: a RevenueCat `meetspot_pro` entitlement (checked server side) lifts the quota
    rc_user = raw_request.headers.get("x-rc-app-user-id") if raw_request else None
    is_pro = bool(rc_user) and await revenuecat.has_pro(rc_user)
    quota_applies = bool(client_ip and quota.FREE_DAILY_LIMIT > 0 and not is_pro)

    if quota_applies:
        try:
            from app.db.database import AsyncSessionLocal
            from app.db import payment_crud

            async with AsyncSessionLocal() as db:
                used_today = await payment_crud.get_free_usage_today(db, client_ip)
                if used_today >= quota.FREE_DAILY_LIMIT:
                    return _quota_exceeded_response(used_today, start_time, lang)
        except Exception as e:
            logger.error(f"free_quota_check_failed error_type={type(e).__name__}")
            raise HTTPException(
                status_code=503,
                detail=(
                    "Quota service temporarily unavailable. Please try again later."
                    if lang == "en"
                    else "配额服务暂时不可用，请稍后重试"
                ),
            )

    try:
        async with _get_request_semaphore():
            result = await asyncio.wait_for(
                work_coro_factory(), timeout=REQUEST_TIMEOUT_SECONDS
            )
    except asyncio.TimeoutError:
        logger.warning(f"request_timed_out timeout_s={REQUEST_TIMEOUT_SECONDS}")
        return {
            "success": False,
            "processing_time": time.time() - start_time,
            "message": "Request timed out. Please try again later."
            if lang == "en"
            else "请求超时，请稍后重试",
        }

    if quota_applies and client_ip and isinstance(result, dict) and result.get("success"):
        try:
            from app.db.database import AsyncSessionLocal
            from app.db import payment_crud

            async with AsyncSessionLocal() as db:
                consumed, used_today = await payment_crud.try_consume_free_use(
                    db=db,
                    ip_address=client_ip,
                    daily_limit=quota.FREE_DAILY_LIMIT,
                )
                if not consumed:
                    logger.info("free_quota_race_lost")
                    return _quota_exceeded_response(used_today, start_time, lang)
        except Exception as e:
            logger.warning(f"free_quota_consume_failed error_type={type(e).__name__}")

    return result


async def _find_meetspot_core(
    payload: MeetSpotRequest, raw_request: Request | None = None
):
    """Core admission + execution pipeline shared by /api/find_meetspot and /recommend."""
    start_time = time.time()
    lang = (
        payload.language
        if payload.language in ("zh", "en")
        else (detect_language(raw_request) if raw_request else "zh")
    )
    return await _run_with_admission(
        payload,
        raw_request,
        lang,
        start_time,
        lambda: _process_meetspot_request(payload, start_time, lang),
    )


@app.post("/api/find_meetspot")
@limiter.limit("20/minute")
async def find_meetspot(request: Request, payload: MeetSpotRequest):
    """统一的会面地点推荐入口 - 智能路由

    根据请求复杂度自动选择最优模式：
    - 简单请求: 规则+LLM模式 (快速，0.3-0.8秒)
    - 复杂请求: Agent模式 (深度分析，3-8秒)
    """
    return await _find_meetspot_core(payload, request)


async def _process_meetspot_request(
    request: MeetSpotRequest,
    start_time: float,
    lang: str = "zh",
):
    """实际处理推荐请求的内部函数"""
    complexity = assess_request_complexity(request, agent_available=agent_available)
    logger.info(
        f"smart_route score={complexity['complexity_score']} "
        f"use_agent={complexity['use_agent']} reason_count={len(complexity['reasons'])}"
    )

    try:
        logger.debug(
            f"meetspot_request_received location_count={len(request.locations)} lang={lang}"
        )

        if not _has_map_api_key(lang):
            raise HTTPException(
                status_code=500, detail=_t("api.error.amap_not_configured", lang)
            )

        # ========== 智能路由：根据复杂度选择模式 ==========
        if complexity["use_agent"]:
            logger.info("agent_mode_invoked")
            try:
                agent = _create_agent_for_lang(lang)
                agent_result = await asyncio.wait_for(
                    agent.recommend(
                        locations=request.locations,
                        keywords=request.keywords or "咖啡馆",
                        requirements=request.user_requirements or "",
                    ),
                    timeout=AGENT_TIMEOUT,
                )

                processing_time = time.time() - start_time
                logger.info(
                    f"agent_mode_completed processing_time_ms={int(processing_time * 1000)}"
                )

                return {
                    "success": agent_result.get("success", False),
                    "html_url": None,  # Agent模式暂不生成HTML
                    "locations_count": len(request.locations),
                    "processing_time": processing_time,
                    "message": "Agent智能推荐完成",
                    "output": agent_result.get("recommendation", ""),
                    "mode": "agent",
                    "complexity_score": complexity["complexity_score"],
                    "complexity_reasons": complexity["reasons"],
                    "agent_data": {
                        "geocode_results": agent_result.get("geocode_results", []),
                        "center_point": agent_result.get("center_point"),
                        "search_results": agent_result.get("search_results", []),
                        "steps_executed": agent_result.get("steps_executed", 0),
                    },
                }
            except asyncio.TimeoutError:
                logger.warning(f"agent_mode_timeout timeout_s={AGENT_TIMEOUT}")
            except Exception as agent_error:
                logger.warning(
                    f"agent_mode_fallback error_type={type(agent_error).__name__}"
                )

        # ========== 规则+LLM模式（默认/降级） ==========
        if config:
            recommender = CafeRecommender()

            pre_resolved_coords = None
            if request.location_coords:
                pre_resolved_coords = [
                    {
                        "name": coord.name,
                        "address": coord.address,
                        "lng": coord.lng,
                        "lat": coord.lat,
                        "city": coord.city or "",
                    }
                    for coord in request.location_coords
                ]
                logger.info(f"pre_resolved_coords count={len(pre_resolved_coords)}")

            result = await recommender.execute(
                locations=request.locations,
                keywords=request.keywords or "咖啡馆",
                place_type=request.place_type or "",
                user_requirements=request.user_requirements or "",
                min_rating=request.min_rating or 0.0,
                max_distance=request.max_distance or 100000,
                price_range=request.price_range or "",
                pre_resolved_coords=pre_resolved_coords,
                language=lang,
                commute_budgets=request.commute_budgets,
                transport_mode=request.transport_mode or "TRANSIT",
                tastes=request.tastes,
            )

            processing_time = time.time() - start_time
            output_text = result.output
            html_url = result.html_url

            response_data = {
                "success": True,
                "html_url": html_url,
                "locations_count": len(request.locations),
                "processing_time": processing_time,
                "message": "Recommendation generated successfully"
                if lang == "en"
                else "推荐生成成功",
                "output": output_text,
                "mode": "rule_llm",
                "complexity_score": complexity["complexity_score"],
                "complexity_reasons": complexity["reasons"],
            }

            logger.info(
                f"recommendation_completed location_count={len(request.locations)} "
                f"has_html={html_url is not None} "
                f"processing_time_ms={int(processing_time * 1000)} mode=rule_llm"
            )
            return response_data

        raise HTTPException(
            status_code=500, detail=_t("api.error.config_error", lang)
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"recommendation_failed error_type={type(e).__name__}")
        processing_time = time.time() - start_time
        return {
            "success": False,
            "processing_time": processing_time,
            "message": "Recommendation failed. Please try again later."
            if lang == "en"
            else "推荐失败，请稍后重试",
        }


@app.post("/api/find_meetspot_agent")
@limiter.limit("10/minute")
async def find_meetspot_agent(request: Request, payload: MeetSpotRequest):
    """Agent 模式的会面地点推荐功能

    使用 AI Agent 进行智能推荐，支持：
    - 自主规划推荐流程
    - 智能分析场所特点
    - 生成个性化推荐理由
    """
    start_time = time.time()
    # 口味排序只在英文 / Google 路径可用，没指定语言但带了口味时按英文处理
    has_tastes = any((t or "").strip() for t in (payload.tastes or []))
    lang = (
        payload.language
        if payload.language in ("zh", "en")
        else ("en" if has_tastes else detect_language(request))
    )

    async def _run_agent_or_fallback():
        try:
            logger.debug(
                f"agent_request_received location_count={len(payload.locations)} lang={lang}"
            )

            if not agent_available:
                logger.warning("agent_unavailable_fallback")
                return await _process_meetspot_request(payload, start_time, lang)

            if not _has_map_api_key(lang):
                raise HTTPException(
                    status_code=500, detail=_t("api.error.amap_not_configured", lang)
                )

            agent = _create_agent_for_lang(lang)
            result = await agent.recommend(
                locations=payload.locations,
                keywords=payload.keywords or "咖啡馆",
                requirements=payload.user_requirements or "",
                tastes=payload.tastes,
                language=lang,
            )

            processing_time = time.time() - start_time
            logger.info(
                f"agent_completed success={result.get('success', False)} "
                f"processing_time_ms={int(processing_time * 1000)}"
            )

            return {
                "success": result.get("success", False),
                "mode": "agent",
                "recommendation": result.get("recommendation", ""),
                "geocode_results": result.get("geocode_results", []),
                "center_point": result.get("center_point"),
                "search_results": result.get("search_results", []),
                "taste_ranking": result.get("taste_ranking"),
                "tool_trace": result.get("tool_trace", []),
                "steps_executed": result.get("steps_executed", 0),
                "locations_count": len(payload.locations),
                "processing_time": processing_time,
                "message": "Agent 推荐生成成功" if result.get("success") else "推荐失败",
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"agent_request_failed error_type={type(e).__name__}")
            # Call _process_meetspot_request directly to avoid semaphore deadlock and double quota charge.
            try:
                fallback_result = await _process_meetspot_request(
                    payload, start_time, lang
                )
                if isinstance(fallback_result, dict):
                    fallback_result["mode"] = "rule_fallback"
                return fallback_result
            except HTTPException:
                raise
            except Exception as fallback_err:
                logger.error(
                    f"agent_fallback_failed error_type={type(fallback_err).__name__}"
                )
                return {
                    "success": False,
                    "mode": "agent",
                    "processing_time": time.time() - start_time,
                    "message": "Agent recommendation failed. Please try again later."
                    if lang == "en"
                    else "Agent 推荐失败，请稍后重试",
                }

    return await _run_with_admission(
        payload, request, lang, start_time, _run_agent_or_fallback
    )


@app.post("/recommend")
@limiter.limit("20/minute")
async def get_recommendations(request: Request, payload: LocationRequest):
    """兼容性API端点 - 统一响应格式"""
    meetspot_request = MeetSpotRequest(
        locations=payload.locations,
        keywords=payload.venue_types[0] if payload.venue_types else "咖啡馆",
        user_requirements=payload.user_requirements,
    )
    return await _find_meetspot_core(meetspot_request, request)


_AMAP_PROXY_ALLOWLIST: dict[str, str] = {
    "v4/map/styles": "https://webapi.amap.com/v4/map/styles",
    "v3/assistant/inputtips": "https://restapi.amap.com/v3/assistant/inputtips",
    "v3/place/text": "https://restapi.amap.com/v3/place/text",
    "v3/place/around": "https://restapi.amap.com/v3/place/around",
    "v3/place/detail": "https://restapi.amap.com/v3/place/detail",
    "v3/geocode/geo": "https://restapi.amap.com/v3/geocode/geo",
    "v3/geocode/regeo": "https://restapi.amap.com/v3/geocode/regeo",
    "v3/config/district": "https://restapi.amap.com/v3/config/district",
    "v3/ip": "https://restapi.amap.com/v3/ip",
}


def _resolve_amap_proxy_target(raw_path: str) -> str:
    """严格白名单校验高德代理路径，阻断路径穿越与任意主机 SSRF。"""
    if not raw_path or any(
        ch in raw_path for ch in ("\\", "%", "@", "\r", "\n", "\x00")
    ):
        raise HTTPException(status_code=403, detail="Disallowed AMap proxy path")
    if ".." in raw_path or "//" in raw_path:
        raise HTTPException(status_code=403, detail="Disallowed AMap proxy path")
    normalized = raw_path.lstrip("/")
    target = _AMAP_PROXY_ALLOWLIST.get(normalized)
    if not target:
        raise HTTPException(status_code=403, detail="Disallowed AMap proxy path")
    return target


@app.get("/_AMapService/{path:path}", include_in_schema=False)
@limiter.limit("60/minute")
async def amap_service_proxy(request: Request, path: str):
    """高德安全密钥服务端代理：仅转发白名单 REST 路径并在服务端附加 jscode。"""
    target_url = _resolve_amap_proxy_target(path)
    jscode = amap_security_js_code(getattr(config, "amap", None))
    params = [
        (k, v)
        for k, v in request.query_params.multi_items()
        if k.lower() != "jscode"
    ]
    if jscode:
        params.append(("jscode", jscode))
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            upstream = await client.get(target_url, params=params)
    except httpx.HTTPError as e:
        logger.error(f"amap_proxy_failed error_type={type(e).__name__}")
        raise HTTPException(status_code=502, detail="Upstream map service error")
    if 300 <= upstream.status_code < 400:
        raise HTTPException(status_code=502, detail="Upstream redirect blocked")
    raw_content_type = upstream.headers.get("content-type", "application/json")
    media_type = raw_content_type.split(";")[0].strip() or "application/json"
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=media_type,
    )


@app.get("/api/config/amap")
async def get_amap_config():
    """返回 AMap 前端公开配置（仅返回 JS API key，不暴露 security_js_code）。"""
    return amap_browser_config(getattr(config, "amap", None))


@app.get("/api/config/google_maps")
async def get_google_maps_config():
    """返回 Google Maps 配置（用于 /en/ 国际场景前端地图加载）

    与高德 key 不同的是，Google Maps JS API 的 key 限制由 referer / IP 在 GCP 控制台配置，
    这里直接返回；前端在没有 key 时应优雅降级（不渲染地图，仅显示列表）
    """
    api_key = GOOGLE_MAPS_API_KEY
    if not api_key and config and hasattr(config, "google_maps") and config.google_maps:
        api_key = getattr(config.google_maps, "api_key", "")
    return {"api_key": api_key}


@app.get("/api/config/revenuecat")
async def get_revenuecat_config():
    """RevenueCat public (Test Store) key for the macOS app paywall; safe to expose."""
    return {"public_key": os.getenv("REVENUECAT_PUBLIC_KEY", "")}


@app.get("/api/config/analytics")
async def get_analytics_config():
    """返回分析追踪配置（百度统计 + GA4）"""
    return {
        "baidu_tongji_id": os.getenv("BAIDU_TONGJI_ID", ""),
        "ga4_measurement_id": os.getenv("GA4_MEASUREMENT_ID", ""),
    }


@app.get("/api/status")
async def api_status():
    """API状态检查"""
    return {
        "status": "healthy",
        "service": "MeetSpot",
        "version": "1.0.0",
        "platform": "Multi-platform",
        "features": "Complete" if config else "Limited",
        "timestamp": time.time(),
    }


# 如果直接运行此文件（本地测试）
if __name__ == "__main__":
    import uvicorn

    print("🚀 启动 MeetSpot 完整功能服务器...")
    uvicorn.run(app, host="0.0.0.0", port=8000, proxy_headers=False)
