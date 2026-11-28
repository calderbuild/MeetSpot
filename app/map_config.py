"""Public map settings shared by Finder and generated recommendation pages."""

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import AMapSettings


def amap_browser_config(settings: "AMapSettings | None") -> dict[str, str]:
    return {
        "api_key": os.getenv("AMAP_JS_API_KEY") or getattr(settings, "js_api_key", "") or "",
        "security_js_code": os.getenv("AMAP_SECURITY_JS_CODE")
        or getattr(settings, "security_js_code", "") or "",
    }
