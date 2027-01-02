"""JWT 工具函数与统一用户依赖。"""

import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from jwt.exceptions import PyJWTError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.crud import get_user_by_id
from app.db.database import get_db


MIN_SECRET_KEY_BYTES = 32
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_DAYS = int(os.getenv("ACCESS_TOKEN_EXPIRE_DAYS", "7"))
_EPHEMERAL_SECRET = secrets.token_urlsafe(32)

bearer_scheme = HTTPBearer(auto_error=False)


def _sms_auth_enabled() -> bool:
    return os.getenv("ENABLE_SMS_AUTH", "false").strip().lower() == "true"


def _validate_secret_length(secret: str) -> str:
    if len(secret.encode("utf-8")) < MIN_SECRET_KEY_BYTES:
        raise RuntimeError(
            f"JWT_SECRET_KEY must be set to at least {MIN_SECRET_KEY_BYTES} bytes"
        )
    return secret


def _resolve_secret_key() -> str:
    """解析 JWT 签名密钥：开启短信认证或显式配置时强制 >=32 字节，否则使用进程级随机密钥拒绝伪造令牌。"""
    env_secret = os.getenv("JWT_SECRET_KEY", "").strip()
    if env_secret:
        return _validate_secret_length(env_secret)
    if _sms_auth_enabled():
        raise RuntimeError(
            f"JWT_SECRET_KEY must be configured (at least {MIN_SECRET_KEY_BYTES} bytes) when ENABLE_SMS_AUTH=true"
        )
    return _EPHEMERAL_SECRET


def _get_signing_secret_key() -> str:
    """签发令牌时必须显式提供 >=32 字节的 JWT_SECRET_KEY（始终 fail closed）。"""
    env_secret = os.getenv("JWT_SECRET_KEY", "").strip()
    if not env_secret:
        raise RuntimeError(
            f"JWT_SECRET_KEY must be set to at least {MIN_SECRET_KEY_BYTES} bytes"
        )
    return _validate_secret_length(env_secret)


def create_access_token(data: dict) -> str:
    """生成带过期时间的JWT。"""
    secret_key = _get_signing_secret_key()
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, secret_key, algorithm=ALGORITHM)


def decode_token(token: str) -> Optional[dict]:
    """解码并验证JWT；开启短信认证时密钥缺失/过短会 fail closed 抛出 RuntimeError。"""
    secret_key = _resolve_secret_key()
    try:
        return jwt.decode(token, secret_key, algorithms=[ALGORITHM])
    except PyJWTError:
        return None


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
):
    """FastAPI 依赖：获取当前用户。"""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="缺少认证信息"
        )

    payload = decode_token(credentials.credentials)
    if not payload or "sub" not in payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="令牌无效")

    user = await get_user_by_id(db, payload["sub"])
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在")

    return user
