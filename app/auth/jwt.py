"""JWT 工具函数与统一用户依赖。"""

import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.crud import get_user_by_id
from app.db.database import get_db

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_DAYS = int(os.getenv("ACCESS_TOKEN_EXPIRE_DAYS", "7"))
_EPHEMERAL_SECRET = secrets.token_urlsafe(32)

bearer_scheme = HTTPBearer(auto_error=False)


def _resolve_secret_key() -> str:
    """解析 JWT 签名密钥：开启短信认证时强制配置 JWT_SECRET_KEY，否则使用进程级随机密钥。"""
    env_secret = os.getenv("JWT_SECRET_KEY", "").strip()
    if env_secret:
        return env_secret
    if os.getenv("ENABLE_SMS_AUTH", "false").strip().lower() == "true":
        raise RuntimeError(
            "JWT_SECRET_KEY must be configured when ENABLE_SMS_AUTH=true"
        )
    return _EPHEMERAL_SECRET


SECRET_KEY = _resolve_secret_key()


def create_access_token(data: dict) -> str:
    """生成带过期时间的JWT。"""
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, _resolve_secret_key(), algorithm=ALGORITHM)


def decode_token(token: str) -> Optional[dict]:
    """解码并验证JWT。"""
    try:
        return jwt.decode(token, _resolve_secret_key(), algorithms=[ALGORITHM])
    except (JWTError, RuntimeError):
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
