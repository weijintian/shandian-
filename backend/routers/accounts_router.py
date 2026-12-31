from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import SocialAccount, User
from backend.auth import get_current_user, require_admin
from backend.routers.store_router import get_or_create_store
from backend.agents.llm_client import chat_completion, resolve_llm_config

router = APIRouter(prefix="/api", tags=["矩阵账号与连通性检测"])


class CreateAccountRequest(BaseModel):
    platform: str = "douyin"
    account_name: str
    account_type: str = "enterprise"
    city_poi: str = ""
    daily_reply_limit: int = 40
    notes: str = ""


class UpdateAccountStatusRequest(BaseModel):
    status: str


@router.get("/accounts")
def list_accounts(
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items = db.query(SocialAccount).order_by(SocialAccount.id.desc()).all()
    return [
        {
            "id": a.id,
            "platform": a.platform,
            "account_name": a.account_name,
            "account_type": a.account_type,
            "city_poi": a.city_poi,
            "daily_reply_limit": a.daily_reply_limit,
            "today_reply_used": a.today_reply_used,
            "status": a.status,
            "notes": a.notes,
        }
        for a in items
    ]


@router.post("/accounts")
def create_account(
    req: CreateAccountRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    acc = SocialAccount(
        platform=req.platform,
        account_name=req.account_name.strip(),
        account_type=req.account_type,
        city_poi=req.city_poi.strip(),
        daily_reply_limit=req.daily_reply_limit,
        notes=req.notes.strip(),
        status="online",
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return {"id": acc.id, "message": "矩阵账号添加成功"}


@router.patch("/accounts/{acc_id}")
def update_account_status(
    acc_id: int,
    req: UpdateAccountStatusRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    acc = db.query(SocialAccount).filter(SocialAccount.id == acc_id).first()
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")
    acc.status = req.status
    db.commit()
    return {"ok": True}


@router.delete("/accounts/{acc_id}")
def delete_account(
    acc_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    acc = db.query(SocialAccount).filter(SocialAccount.id == acc_id).first()
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")
    db.delete(acc)
    db.commit()
    return {"ok": True}


@router.post("/store/test-llm")
async def test_llm_connection(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    store = get_or_create_store(db)
    cfg = resolve_llm_config(store)
    if not cfg["api_key"]:
        return {
            "ok": False,
            "mode": "fallback",
            "message": "未配置大模型 API Key，当前运行在【内置规则引擎】模式（可直接体验全流程，填入 DeepSeek/通义/豆包 Key 后开启真实大模型）。",
        }
    ans = await chat_completion(
        "你是连通性测试助手，请用10个字以内回复确认在线。",
        "你好，请回复在线确认",
        store=store,
        temperature=0.1,
    )
    if ans:
        return {"ok": True, "mode": "llm", "message": f"大模型连通成功（{cfg['model']}）：{ans.strip()}"}
    return {"ok": False, "mode": "error", "message": "API Key 或 Base URL 调用失败，请检查密钥与余额。"}
