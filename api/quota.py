"""Quota settings shared by recommendation admission and balance reporting."""

import os

from fastapi import Request


FREE_DAILY_LIMIT = int(os.getenv("FREE_DAILY_LIMIT", "1"))


def client_ip(request: Request) -> str:
    """Extract client IP without trusting caller-spoofable leftmost X-Forwarded-For."""
    cf_ip = request.headers.get("cf-connecting-ip", "").strip()
    if cf_ip:
        return cf_ip
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        parts = [part.strip() for part in forwarded.split(",") if part.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"
