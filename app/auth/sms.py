"""短信验证码工具（需显式开启 ENABLE_SMS_AUTH=true 才允许下发与校验）。"""

from __future__ import annotations

import hmac
import os
import secrets
import time
from typing import Dict, Tuple

OTP_TTL_SECONDS = 300
_code_store: Dict[str, Tuple[str, float]] = {}


def is_sms_auth_enabled() -> bool:
    """默认关闭短信登录，仅在显式配置 ENABLE_SMS_AUTH=true 时启用。"""
    return os.getenv("ENABLE_SMS_AUTH", "false").strip().lower() == "true"


async def send_login_code(phone: str) -> str:
    """生成随机 6 位一次性验证码并记录过期时间。"""
    if not is_sms_auth_enabled():
        raise RuntimeError("SMS authentication is disabled")

    code = f"{secrets.randbelow(1_000_000):06d}"
    _code_store[phone] = (code, time.monotonic() + OTP_TTL_SECONDS)
    return code


def validate_code(phone: str, code: str) -> bool:
    """常时间校验一次性验证码，校验通过或过期后立即失效。"""
    if not is_sms_auth_enabled():
        return False

    record = _code_store.get(phone)
    if not record:
        return False

    stored_code, expires_at = record
    if time.monotonic() > expires_at:
        _code_store.pop(phone, None)
        return False

    if not code or not hmac.compare_digest(stored_code, code):
        return False

    _code_store.pop(phone, None)
    return True
