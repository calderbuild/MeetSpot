"""短信验证码(Mock版)。"""

import hmac
import time
from typing import Dict, Tuple


MOCK_CODE = "123456"
MAX_CODE_STORE_SIZE = 1000
CODE_TTL_SECONDS = 300
_code_store: Dict[str, Tuple[str, float]] = {}


def _purge_expired(now: float) -> None:
    expired = [phone for phone, (_, expires_at) in _code_store.items() if expires_at <= now]
    for phone in expired:
        _code_store.pop(phone, None)


def clear_code_store() -> None:
    """清空内存验证码缓存。"""
    _code_store.clear()


async def send_login_code(phone: str) -> str:
    """Mock发送验证码，固定返回`123456`。

    - 真实环境可替换为短信网关调用
    - 限制缓存容量与过期时间，避免内存无界增长
    """
    now = time.monotonic()
    _purge_expired(now)
    _code_store.pop(phone, None)
    while len(_code_store) >= MAX_CODE_STORE_SIZE:
        oldest_phone = next(iter(_code_store))
        _code_store.pop(oldest_phone, None)
    _code_store[phone] = (MOCK_CODE, now + CODE_TTL_SECONDS)
    return MOCK_CODE


def validate_code(phone: str, code: str) -> bool:
    """校验验证码并按过期时间与单次使用清理。"""
    now = time.monotonic()
    _purge_expired(now)
    entry = _code_store.get(phone)
    if entry is None:
        return False
    stored_code, _ = entry
    if hmac.compare_digest(stored_code, code):
        _code_store.pop(phone, None)
        return True
    return False

