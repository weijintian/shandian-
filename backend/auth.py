from datetime import datetime, timedelta
from typing import Optional
import hashlib
import hmac
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import get_db
from backend.models import User

security = HTTPBearer(auto_error=False)


import secrets


def hash_password(password: str) -> str:
    salt=secrets.token_hex(16)
    value=hashlib.pbkdf2_hmac("sha256",password.encode(),salt.encode(),600000).hex()
    return f"v2${salt}${value}"


def legacy_password(password: str) -> str:
    salt = "ktv_agent_salt_v1"
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000
    ).hex()


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if hashed_password.startswith("v2$"):
        _,salt,expected=hashed_password.split("$")
        value=hashlib.pbkdf2_hmac("sha256",plain_password.encode(),salt.encode(),600000).hex()
        return hmac.compare_digest(value,expected)
    return hmac.compare_digest(legacy_password(plain_password), hashed_password)


def create_access_token(user_id: int, username: str, role: str, password_hash: str="") -> str:
    expire = datetime.utcnow() + timedelta(hours=settings.ACCESS_TOKEN_EXPIRE_HOURS)
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "exp": expire,
    }
    if password_hash.startswith("v2$"):
        payload["revision"]=password_hash.split("$")[1]
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: Session = Depends(get_db),
) -> User:
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或登录已过期，请重新登录",
        )
    try:
        payload = jwt.decode(
            credentials.credentials, settings.SECRET_KEY, algorithms=["HS256"]
        )
        user_id = int(payload.get("sub"))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录凭证无效或已过期",
        )

    user = db.query(User).filter(User.id == user_id, User.is_active == True).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="账号不存在或已被禁用",
        )
    if user.password_hash.startswith("v2$") and payload.get("revision")!=user.password_hash.split("$")[1]:
        raise HTTPException(401,"密码已变更，请重新登录")
    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="仅管理员可执行此操作",
        )
    return current_user
