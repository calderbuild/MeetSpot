"""Public map settings shared by Finder and generated recommendation pages."""

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import AMapSettings


def amap_browser_config(settings: "AMapSettings | None") -> dict[str, str]:
    """Return only public browser AMap settings; never expose security_js_code."""
    return {
        "api_key": os.getenv("AMAP_JS_API_KEY") or getattr(settings, "js_api_key", "") or "",
    }


def amap_security_js_code(settings: "AMapSettings | None") -> str:
    """Server-only helper returning AMap JS security code for the /_AMapService proxy."""
    return (
        os.getenv("AMAP_SECURITY_JS_CODE")
        or getattr(settings, "security_js_code", "")
        or ""
    )
