import json
from typing import Optional
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import StoreProfile, User
from backend.auth import get_current_user

router = APIRouter(prefix="/api/store", tags=["门店知识库与系统配置"])


class StoreUpdateRequest(BaseModel):
    store_name: Optional[str] = None
    city: Optional[str] = None
    district: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    wechat_id: Optional[str] = None
    business_hours: Optional[str] = None
    packages_json: Optional[str] = None
    highlights: Optional[str] = None
    forbidden_words: Optional[str] = None
    auto_reply_enabled: Optional[bool] = None
    llm_api_key: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    kling_api_key: Optional[str] = None
    douyin_collector_url: Optional[str] = None
    douyin_collector_token: Optional[str] = None


def get_or_create_store(db: Session) -> StoreProfile:
    store = db.query(StoreProfile).first()
    if not store:
        store = StoreProfile()
        db.add(store)
        db.commit()
        db.refresh(store)
    return store


@router.get("")
def get_store_profile(
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    s = get_or_create_store(db)
    return {
        "id": s.id,
        "store_name": s.store_name,
        "city": s.city,
        "district": s.district,
        "address": s.address,
        "phone": s.phone,
        "wechat_id": s.wechat_id,
        "business_hours": s.business_hours,
        "packages_json": s.packages_json,
        "highlights": s.highlights,
        "forbidden_words": s.forbidden_words,
        "auto_reply_enabled": s.auto_reply_enabled,
        "llm_api_key": s.llm_api_key,
        "llm_base_url": s.llm_base_url,
        "llm_model": s.llm_model,
        "kling_api_key": s.kling_api_key,
        "douyin_collector_url": s.douyin_collector_url,
        "douyin_collector_token": s.douyin_collector_token,
    }


@router.put("")
def update_store_profile(
    req: StoreUpdateRequest,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    s = get_or_create_store(db)
    data = req.model_dump(exclude_unset=True)
    if "packages_json" in data and data["packages_json"]:
        # 校验 JSON 合法性
        json.loads(data["packages_json"])
    for k, v in data.items():
        setattr(s, k, v)
    db.commit()
    db.refresh(s)
    return {"ok": True, "message": "门店知识库与系统配置已保存"}
