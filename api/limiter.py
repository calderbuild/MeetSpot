"""Shared slowapi rate limiter keyed by spoof-resistant client IP."""

from slowapi import Limiter

from api import quota

limiter = Limiter(
    key_func=quota.client_ip,
    default_limits=["120/minute"],
)
