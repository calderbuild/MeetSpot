"""Quota settings shared by recommendation admission and balance reporting."""

import os

from fastapi import Request


FREE_DAILY_LIMIT = int(os.getenv("FREE_DAILY_LIMIT", "1"))


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
