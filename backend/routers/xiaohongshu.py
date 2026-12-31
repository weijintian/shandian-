"""Receive authorized note comments only. Never fetch URLs or post replies."""

import asyncio
from datetime import datetime
from hashlib import sha256
import json
import re
from secrets import compare_digest
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Column, ForeignKey, Integer, String
from sqlalchemy.orm import Session

from backend.agents.intent_agent import analyze_lead_intent
from backend.agents.reply_agent import generate_anti_ban_replies
from backend.auth import get_current_user
from backend.comment_time import comment_time
from backend.config import settings
from backend.database import Base, get_db
from backend.models import Lead, User
from backend.routers.radar_leads_router import CommentStamp
from backend.routers.store_router import get_or_create_store


router = APIRouter(prefix="/api", tags=["小红书授权导入"])
push_auth = HTTPBearer(auto_error=False, scheme_name="XiaohongshuWebhook")
# The workbench runs as one process. Serialize retries across both entry points,
# without holding the Douyin scheduler lock during model requests.
import_lock = asyncio.Lock()


class CommentReceipt(Base):
    __tablename__ = "xhs_comment_receipts"
    key = Column(String(132), primary_key=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, unique=True)


class NoteComment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    author_name: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=4096)
    source_video_url: str = Field(min_length=1, max_length=2048)
    source_video_title: str = Field("", max_length=256)
    author_id: str = Field("", max_length=128)
    external_id: str = Field("", max_length=128)
    commented_at: Optional[datetime] = None

    @field_validator("source_video_url")
    @classmethod
    def note_url(cls, value):
        # Exact authority checks reject embedded credentials, ports and lookalike hosts.
        if re.search(r"[\s\\\x00-\x1f\x7f]", value):
            raise ValueError("请使用完整的小红书笔记链接")
        parsed = urlsplit(value)
        host = parsed.netloc.lower()
        if parsed.scheme != "https":
            raise ValueError("小红书来源必须使用 HTTPS")
        if host in {"www.xiaohongshu.com", "xiaohongshu.com", "m.xiaohongshu.com"}:
            note = re.fullmatch(
                r"/(?:explore|discovery/item|user/profile/[0-9a-fA-F]{24})/([0-9a-fA-F]{24})/?",
                parsed.path,
            )
            if note:
                return "https://www.xiaohongshu.com/explore/" + note[1].lower()
        if host in {"xhslink.com", "www.xhslink.com"} and re.fullmatch(
            r"/(?:[a-zA-Z]/)?[0-9a-zA-Z_-]{4,128}/?", parsed.path
        ):
            return "https://xhslink.com" + parsed.path.rstrip("/")
        raise ValueError("请输入小红书笔记链接或 xhslink.com 分享短链")

    @field_validator("commented_at", mode="before")
    @classmethod
    def published(cls, value):
        if value is None or value == "":
            return None
        if isinstance(value, (int, str)) and re.fullmatch(
            r"(?:[0-9]{10}(?:[0-9]{3})?|[0-9]{4}-[0-9]{2}-[0-9]{2}[T ].+)", str(value)
        ):
            parsed = comment_time(value)
            if parsed:
                return parsed
        raise ValueError("评论时间需为含时区的 ISO 日期时间或秒、毫秒时间戳，且不能晚于当前时间")

    def fingerprint(self):
        parts = [self.source_video_url, self.author_name, self.content, self.author_id]
        return "raw:" + sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[NoteComment] = Field(min_length=1, max_length=20)


def verify_push(credentials: Optional[HTTPAuthorizationCredentials] = Depends(push_auth)):
    token = settings.XHS_WEBHOOK_TOKEN.strip()
    if not token:
        raise HTTPException(503, "未启用小红书数据推送")
    if not credentials or not compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(403, "小红书推送身份验证失败")


def new_comments(db, items):
    seen = set()
    for item in items:
        raw = item.fingerprint()
        key = "id:" + item.external_id if item.external_id else raw
        if key in seen or db.get(CommentReceipt, key):
            continue
        if not item.external_id:
            # Also recognize an earlier push with an ID or a historical CRM import.
            existing = db.query(Lead.id).filter_by(
                platform="xiaohongshu", source_video_url=item.source_video_url,
                author_name=item.author_name, content=item.content, author_id=item.author_id,
            ).first()
            if existing:
                continue
        seen.update((key, raw))
        yield key, item


async def receive(batch: Batch, db: Session, source: str):
    async with import_lock:
        fresh = list(new_comments(db, batch.items))
        duplicates = len(batch.items) - len(fresh)
        if not fresh:
            return {"imported": 0, "duplicates": duplicates, "high_intent": 0}

        store = get_or_create_store(db)
        limit = asyncio.Semaphore(3)

        async def prepare(item):
            async with limit:
                title = item.source_video_title or "小红书笔记"
                analysis = await analyze_lead_intent(item.content, title, store=store)
                replies = []
                if analysis["intent_level"] in ("A", "B"):
                    replies = await generate_anti_ban_replies(
                        comment=item.content, author_name=item.author_name,
                        scene_tags=analysis["scene_tags"], store=store,
                    )
                return Lead(
                    platform="xiaohongshu", source_type=source,
                    source_video_title=title, source_video_url=item.source_video_url,
                    author_name=item.author_name, author_id=item.author_id, content=item.content,
                    suggested_replies_json=json.dumps(replies, ensure_ascii=False),
                    selected_reply=replies[0]["text"] if replies else "", **analysis,
                )

        # Finish all model calls before beginning the SQLite write transaction.
        leads = await asyncio.gather(*(prepare(item) for _, item in fresh))
        high = sum(lead.intent_level in ("A", "B") for lead in leads)
        for (key, item), lead in zip(fresh, leads):
            lead._published=item.commented_at
            db.add(lead)
            db.flush()  # CRM stage inheritance and A-level alert run on insert.
            db.add(CommentReceipt(key=key, lead_id=lead.id))
            if item.commented_at:
                db.add(CommentStamp(lead_id=lead.id, published=item.commented_at))
        db.commit()
        return {"imported": len(fresh), "duplicates": duplicates, "high_intent": high}


@router.post("/xiaohongshu/import")
async def import_comments(
    batch: Batch, _: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    return await receive(batch, db, "import")


@router.post("/webhooks/xiaohongshu", dependencies=[Depends(verify_push)])
async def push_comments(batch: Batch, db: Session = Depends(get_db)):
    return await receive(batch, db, "comment")
