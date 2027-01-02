"""Quota settings shared by recommendation admission and balance reporting."""

import ipaddress
import os

from fastapi import Request


FREE_DAILY_LIMIT = int(os.getenv("FREE_DAILY_LIMIT", "1"))


def _is_prod_env() -> bool:
    return bool(os.getenv("RENDER") or os.getenv("RAILWAY_ENVIRONMENT"))


def _parse_valid_ip(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _trusted_proxy_hops() -> int:
    raw = os.getenv("TRUSTED_PROXY_HOPS", "0").strip()
    try:
        hops = int(raw)
    except ValueError:
        return 0
    return hops if hops >= 1 else 0


def client_ip(request: Request) -> str:
    """Resolve client IP without trusting spoofable X-Forwarded-For by default.

    Production runs behind Cloudflare -> Render -> uvicorn, so CF-Connecting-IP
    is trusted only when RENDER or RAILWAY_ENVIRONMENT is set and validated as
    an IP literal. X-Forwarded-For is inspected from the right ONLY when
    TRUSTED_PROXY_HOPS (>= 1) is explicitly configured; otherwise the direct
    peer address is returned so forged XFF headers cannot bypass quota.
    """
    if _is_prod_env():
        cf_ip = _parse_valid_ip(request.headers.get("cf-connecting-ip"))
        if cf_ip:
            return cf_ip

    trusted_hops = _trusted_proxy_hops()
    if trusted_hops >= 1:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            hops = [part.strip() for part in forwarded.split(",") if part.strip()]
            if len(hops) >= trusted_hops:
                proxy_ip = _parse_valid_ip(hops[-trusted_hops])
                if proxy_ip:
                    return proxy_ip

    return request.client.host if request.client else "unknown"
