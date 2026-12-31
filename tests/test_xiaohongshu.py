"""Offline acceptance tests for authorized imports and source retries."""

from datetime import datetime
import json
import os

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

for name in ("SECRET_KEY", "ADMIN_PASSWORD", "DOUYIN_WEBHOOK_TOKEN"):
    os.environ.setdefault(name, "test-xhs-only")

from backend.auth import get_current_user
from backend.config import settings
from backend.database import Base, get_db
from backend.models import Lead, StoreProfile, User
from backend.routers import radar_leads_router as radar, xiaohongshu as xhs


IMPORT = "/api/xiaohongshu/import"
PUSH = "/api/webhooks/xiaohongshu"
NOTE = "https://www.xiaohongshu.com/explore/65ab1234567890abcdef1234"
ITEM = dict(author_name="示例", source_video_url=NOTE, content="今晚还有包厢吗？")
TOKEN = "test-only-not-a-real-token"


@pytest.fixture
def workspace(monkeypatch):
    monkeypatch.setattr(settings, "XHS_WEBHOOK_TOKEN", "")
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    async def offline(*args, **kwargs):
        pytest.fail("no real model or URL requests are allowed")
    monkeypatch.setattr(httpx.AsyncClient, "send", offline)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(xhs.router)
    app.include_router(radar.router)
    with Session(engine, autoflush=False) as db, TestClient(app) as client:
        db.add(StoreProfile(city="天津"))
        db.commit()
        app.dependency_overrides[get_db] = lambda: db
        assert client.post(IMPORT, json={"items": [ITEM]}).status_code == 401
        app.dependency_overrides[get_current_user] = lambda: User(id=1, role="staff")
        yield client, db
    engine.dispose()


def test_separate_credentials_and_retry_across_sources(workspace, monkeypatch):
    client, db = workspace
    batch = dict(items=[dict(ITEM, external_id="comment-1")])
    assert client.post(PUSH, json=batch).status_code == 503
    monkeypatch.setattr(settings, "XHS_WEBHOOK_TOKEN", TOKEN)
    assert client.post(PUSH, json=batch).status_code == 403
    assert client.post(PUSH, json=batch, headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert db.query(Lead).count() == 0
    response = client.post(PUSH, json=batch, headers={"Authorization": "Bearer " + TOKEN})
    assert response.json() == dict(imported=1, high_intent=1, duplicates=0)
    assert db.query(Lead).one().source_type == "comment"

    async def no_retry(*args, **kwargs):
        pytest.fail("duplicate should not trigger another analysis")
    monkeypatch.setattr(xhs, "analyze_lead_intent", no_retry)
    changed = dict(batch["items"][0], content="已编辑", author_name="改名")
    assert client.post(IMPORT, json={"items": [changed, ITEM]}).json() == dict(
        imported=0, duplicates=2, high_intent=0,
    )
    assert db.query(xhs.CommentReceipt).count() == 1
    assert db.query(radar.Alert).count() == 0  # Unknown publication time.


def test_external_id_priority_customer_history_and_time(workspace):
    client, db = workspace
    first = dict(ITEM, author_id="same", external_id="1",
                 source_video_title="测试笔记", commented_at="2025-03-06T11:20:00+08:00")
    second = dict(first, external_id="2", commented_at=1735689600000)
    result = client.post(IMPORT, json={"items": [first, second, first, ITEM | {"author_id": "same"}]})
    assert result.json() == dict(imported=2, duplicates=2, high_intent=2)
    assert db.query(Lead).count() == 2
    assert db.query(radar.Alert).count() == 0  # Historical comments.
    assert [row.published for row in db.query(radar.CommentStamp).order_by(
        radar.CommentStamp.lead_id
    )] == [datetime(2025, 3, 6, 3, 20), datetime(2025, 1, 1)]
    customers = client.get("/api/leads?platform=xiaohongshu&intent_level=high").json()
    assert len(customers) == 1 and len(customers[0]["suggested_replies"]) == 3
    assert customers[0]["source_video_title"] == "测试笔记"
    assert customers[0]["source_type"] == "import"
    lead_id = customers[0]["id"]
    assert client.get(f"/api/sales/customer/{lead_id}").json()["count"] == 2
    db.query(Lead).update({Lead.status: "booked"})
    db.commit()
    client.post(IMPORT, json={"items": [dict(first, external_id="3")]})
    assert db.query(Lead).filter_by(status="booked").count() == 3


def test_normalization_and_anonymous_deduplication(workspace):
    client, db = workspace
    mobile = NOTE.replace("/explore/", "/discovery/item/") + "?tracking=unused#abc"
    items = [
        dict(ITEM, source_video_url=mobile),
        dict(ITEM, content="  " + ITEM["content"] + "  "),
        dict(ITEM, author_id="known"),
        dict(ITEM, author_name="另一位"),
        dict(ITEM, content="想了解套餐"),
        dict(ITEM, content="路过", source_video_url="https://xhslink.com/a/Abc123?x=1"),
    ]
    response = client.post(IMPORT, json={"items": items})
    assert response.json() == dict(imported=5, duplicates=1, high_intent=4)
    assert db.query(Lead).filter_by(source_video_url=NOTE).count() == 4
    short = db.query(Lead).filter_by(source_video_url="https://xhslink.com/a/Abc123").one()
    assert short.intent_level == "C" and not json.loads(short.suggested_replies_json)
    assert db.query(Lead).filter_by(intent_level="B").count() == 1
    assert db.query(radar.CommentStamp).count() == 0
    assert client.post(IMPORT, json={"items": items}).json() == dict(imported=0, duplicates=6, high_intent=0)


def test_validate_whole_batch_before_analysis(workspace):
    client, db = workspace
    bad = [
        {"content": " "}, {"author_name": ""}, {"commented_at": "2025-02-01T15:00:00"},
        {"commented_at": "2999-01-01T00:00:00Z"}, {"status": "won"}, {"platform": "douyin"},
    ]
    bad.extend(dict(source_video_url=url) for url in (
        NOTE.replace("https:", "http:"), NOTE.replace(".com", ".com.evil.invalid"),
        NOTE.replace("www.", "user@www."), NOTE.replace(".com", ".com:9999"),
        NOTE.replace("explore", "user/profile"), "https://xhslink.com/",
        "https://xhslink.com/a/../test", "https://xhslink.com/a/%2Fbad",
        "https://xiaohongshu.com/explore/invalid", "javascript:alert(1)",
        "https://xhslink.com/okkk\\@example.org",
    ))
    for values in bad:
        assert client.post(IMPORT, json={"items": [ITEM, dict(ITEM, **values)]}).status_code == 422
    for size in (0, 21):
        assert client.post(IMPORT, json={"items": [ITEM] * size}).status_code == 422
    assert db.query(Lead).count() == 0
    assert client.post(IMPORT, json={"items": [ITEM] * 20}).json()["duplicates"] == 19


def test_simultaneous_retries_do_not_double_analyze_or_alert(workspace, monkeypatch):
    import asyncio

    _, db = workspace
    analysis_calls = []
    analyze = xhs.analyze_lead_intent

    async def interleaved(*args, **kwargs):
        analysis_calls.append(args)
        await asyncio.sleep(0)
        return await analyze(*args, **kwargs)

    async def concurrent():
        monkeypatch.setattr(xhs, "import_lock", asyncio.Lock())
        monkeypatch.setattr(xhs, "analyze_lead_intent", interleaved)
        batch = xhs.Batch(items=[ITEM])
        with Session(db.get_bind(), autoflush=False) as other:
            return await asyncio.gather(
                xhs.receive(batch, db, "import"), xhs.receive(batch, other, "comment"),
            )

    results = asyncio.run(concurrent())
    assert len(analysis_calls) == 1
    assert sum(r["imported"] for r in results) == 1
    assert sum(r["duplicates"] for r in results) == 1
    assert db.query(Lead).count() == 1
    assert db.query(radar.Alert).count() == 0
