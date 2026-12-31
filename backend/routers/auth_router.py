from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import User
from backend.auth import (
    verify_password,
    hash_password,
    create_access_token,
    get_current_user,
    require_admin,
)

router = APIRouter(prefix="/api/auth", tags=["认证与员工管理"])


class LoginRequest(BaseModel):
    username: str
    password: str


class CreateUserRequest(BaseModel):
    username: str
    display_name: str
    password: str
    role: str = "staff"


@router.post("/login")
def login(req: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == req.username.strip()).first()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=400, detail="账号或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="该员工账号已被停用")
    token = create_access_token(user.id, user.username, user.role,user.password_hash)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
        },
    }


@router.get("/me")
def get_me(current_user: User = Depends(get_current_user)):
    return {
        "id": current_user.id,
        "username": current_user.username,
        "display_name": current_user.display_name,
        "role": current_user.role,
    }


@router.get("/users")
def list_users(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    users = db.query(User).order_by(User.id.asc()).all()
    return [
        {
            "id": u.id,
            "username": u.username,
            "display_name": u.display_name,
            "role": u.role,
            "is_active": u.is_active,
            "created_at": u.created_at.isoformat() if u.created_at else "",
        }
        for u in users
    ]


@router.post("/users")
def create_user(
    req: CreateUserRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if not req.username.strip() or not 12<=len(req.password)<=256:
        raise HTTPException(422,"请填写账号和 12 至 256 位密码")
    exists = db.query(User).filter(User.username == req.username.strip()).first()
    if exists:
        raise HTTPException(status_code=400, detail="该登录账号已存在")
    u = User(
        username=req.username.strip(),
        display_name=req.display_name.strip() or req.username.strip(),
        password_hash=hash_password(req.password),
        role=req.role if req.role in ("admin", "staff") else "staff",
        is_active=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return {"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role}


@router.patch("/users/{user_id}/toggle")
def toggle_user(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="不能停用当前管理员账号")
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="员工不存在")
    u.is_active = not u.is_active
    db.commit()
    return {"id": u.id, "is_active": u.is_active}

class PasswordChange(BaseModel):
    current: str
    new_password: str


@router.post("/password")
def change_password(req:PasswordChange,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    if not verify_password(req.current,user.password_hash):
        raise HTTPException(400,"当前密码不正确")
    if not 12<=len(req.new_password)<=256 or req.current==req.new_password:
        raise HTTPException(422,"请使用与旧密码不同的 12 至 256 位密码")
    user.password_hash=hash_password(req.new_password)
    db.commit()
    return {"ok":True}
