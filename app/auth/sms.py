"""短信验证码工具（需显式开启 ENABLE_SMS_AUTH=true 才允许下发与校验）。"""

from __future__ import annotations

import hmac
import os
import secrets
import time
from typing import Dict, Tuple

MAX_CODE_STORE_SIZE = 1000
OTP_TTL_SECONDS = 300
CODE_TTL_SECONDS = OTP_TTL_SECONDS
_code_store: Dict[str, Tuple[str, float]] = {}


def is_sms_auth_enabled() -> bool:
    """默认关闭短信登录，仅在显式配置 ENABLE_SMS_AUTH=true 时启用。"""
    return os.getenv("ENABLE_SMS_AUTH", "false").strip().lower() == "true"


def _purge_expired(now: float) -> None:
    expired = [phone for phone, (_, expires_at) in _code_store.items() if expires_at <= now]
    for phone in expired:
        _code_store.pop(phone, None)


def clear_code_store() -> None:
    """清空内存验证码缓存。"""
    _code_store.clear()


async def send_login_code(phone: str) -> str:
    """生成随机 6 位一次性验证码，限制缓存容量与过期时间。"""
    if not is_sms_auth_enabled():
        raise RuntimeError("SMS authentication is disabled")

    now = time.monotonic()
    _purge_expired(now)
    _code_store.pop(phone, None)
    while len(_code_store) >= MAX_CODE_STORE_SIZE:
        oldest_phone = next(iter(_code_store))
        _code_store.pop(oldest_phone, None)

    code = f"{secrets.randbelow(1_000_000):06d}"
    _code_store[phone] = (code, now + OTP_TTL_SECONDS)
    return code


def validate_code(phone: str, code: str) -> bool:
    """常时间校验一次性验证码，校验通过或过期后立即失效。"""
    if not is_sms_auth_enabled():
        return False

    now = time.monotonic()
    _purge_expired(now)
    record = _code_store.get(phone)
    if not record:
        return False

    stored_code, _ = record
    if not code or not hmac.compare_digest(stored_code, code):
        return False

    _code_store.pop(phone, None)
    return True
