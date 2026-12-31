import json
from time import perf_counter
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.agents.industry import guidance, sample_fields
from backend.agents.intent_agent import analyze_lead_intent
from backend.agents.llm_client import ModelError, resolve_llm_config, validate_api_base
from backend.agents.reply_agent import generate_anti_ban_replies
from backend.auth import get_current_user, require_admin
from backend.config import settings
from backend.database import get_db
from backend.models import StoreGuidance, StoreProfile, User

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
    industry: Optional[str] = Field(None, max_length=64)
    business_description: Optional[str] = Field(None, max_length=3000)
    intent_prompt: Optional[str] = Field(None, max_length=2000)
    reply_style: Optional[str] = Field(None, max_length=500)
    llm_api_key: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    kling_api_key: Optional[str] = None
    douyin_collector_url: Optional[str] = None
    douyin_collector_token: Optional[str] = None


class ModelTestRequest(BaseModel):
    content: str = Field(min_length=1, max_length=1200)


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
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    s = get_or_create_store(db)
    cfg = resolve_llm_config(s)
    admin = user.role == "admin"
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
        **guidance(s),
        "sample_fields": sample_fields(s),
        "llm_api_key": "",
        "llm_configured": bool(cfg["api_key"]),
        "llm_base_url": cfg["base_url"] if admin else "",
        "llm_model": cfg["model"],
        "kling_api_key": "",
        "kling_configured": bool(s.kling_api_key or settings.KLING_API_KEY),
        "douyin_collector_url": s.douyin_collector_url if admin else "",
        "douyin_collector_token": "",
        "collector_token_configured": bool(s.douyin_collector_token or settings.DOUYIN_COLLECTOR_TOKEN),
    }


def _validate_settings(data: dict, store: StoreProfile) -> None:
    if "industry" in data and not data["industry"]:
        raise HTTPException(422, "请输入行业名称")
    if "packages_json" in data:
        try:
            packages = json.loads(data["packages_json"] or "[]")
        except ValueError:
            raise HTTPException(422, "套餐资料格式错误") from None
        if not isinstance(packages, list) or not all(isinstance(p, dict) for p in packages):
            raise HTTPException(422, "套餐资料必须是对象列表")
    for key in ("llm_api_key", "kling_api_key", "douyin_collector_token"):
        if not data.get(key):
            data.pop(key, None)

    cfg = resolve_llm_config(store)
    if "llm_base_url" in data:
        url = data["llm_base_url"].rstrip("/") or settings.LLM_BASE_URL.rstrip("/")
        try:
            validate_api_base(url)
        except ModelError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None
        if cfg["api_key"] and url != cfg["base_url"] and not data.get("llm_api_key"):
            raise HTTPException(422, "变更模型服务地址需同时填写该服务的密钥")
        data["llm_base_url"] = url
    if settings.LLM_API_KEY and not (store.llm_api_key or data.get("llm_api_key")):
        if "llm_model" in data and data["llm_model"] != cfg["model"]:
            raise HTTPException(422, "当前模型由服务器配置。如需切换，请同时填写新密钥")
        # 不将环境配置持久化到门店或覆盖旧地址。
        data.pop("llm_model", None)
        data.pop("llm_base_url", None)
    if "douyin_collector_url" in data and (store.douyin_collector_token or settings.DOUYIN_COLLECTOR_TOKEN):
        if data["douyin_collector_url"] != (store.douyin_collector_url or "") and not data.get("douyin_collector_token"):
            raise HTTPException(422, "变更采集服务地址需同时填写该服务的令牌")


@router.put("")
def update_store_profile(
    req: StoreUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    s = get_or_create_store(db)
    data = {k: v.strip() if isinstance(v, str) else v
            for k, v in req.model_dump(exclude_unset=True, exclude_none=True).items()}
    _validate_settings(data, s)
    for key in guidance(s):
        if key in data:
            if s.guidance is None:
                s.guidance = StoreGuidance()
            setattr(s.guidance, key, data.pop(key))
    for k, v in data.items():
        setattr(s, k, v)
    db.commit()
    return {"ok": True, "message": "门店知识库与系统配置已保存"}


@router.post("/test-ai")
async def test_ai(
    req: ModelTestRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """真实运行分类和回复模型，不写线索、触发提醒或下发消息。"""
    content = req.content.strip()
    if not content:
        raise HTTPException(422, "请输入模拟咨询内容")
    store = get_or_create_store(db)
    cfg = resolve_llm_config(store)
    start = perf_counter()
    stage = "意向识别"
    try:
        analysis = await analyze_lead_intent(content, store=store, strict=True)
        stage = "回复建议"
        replies = await generate_anti_ban_replies(
            content, scene_tags=analysis["scene_tags"], store=store, strict=True
        )
    except ModelError as exc:
        raise HTTPException(exc.status_code, f"{stage}失败，{exc}") from None
    return {"ok": True, "model": cfg["model"], "latency_ms": round((perf_counter()-start)*1000),
            "analysis": analysis, "replies": replies}
