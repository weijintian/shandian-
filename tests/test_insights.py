"""Exercise the real insights and CRM endpoints with a dedicated in-memory DB."""

import os
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

for name in ("SECRET_KEY", "ADMIN_PASSWORD", "DOUYIN_WEBHOOK_TOKEN"):
    os.environ.setdefault(name, "test-insights-only")

from backend.auth import get_current_user
from backend.database import Base, get_db
from backend.models import Lead, MonitorTask, User
from backend.routers import insights, radar_leads_router as radar


@pytest.fixture()
def workspace():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(insights.router)
    app.include_router(radar.router)
    with Session(engine) as db, TestClient(app) as client:
        app.dependency_overrides[get_db] = lambda: db
        assert client.get("/api/insights").status_code == 401
        app.dependency_overrides[get_current_user] = lambda: User(id=1, role="staff")
        yield db, client
    engine.dispose()


def lead(uid, level, status="pending", source="url/1", platform="douyin"):
    return Lead(
        author_id=uid, author_name="顾客", content="咨询" * 100, status=status,
        platform=platform, source_video_url=source, intent_level=level,
        intent_score={"A": 95, "B": 65, "C": 20}[level],
        follow_up_notes="不应出现在看板",
    )


def test_empty_and_unscanned_tasks(workspace):
    db, client = workspace
    db.add(MonitorTask(task_type="keyword", target_value="天津聚会"))
    db.commit()
    data = client.get("/api/insights").json()
    assert data["summary"] == dict(customers=0, high=0, reached=0, won=0, priority=0)
    assert data["platforms"] == []
    assert data["tasks"][0]["customers"] == 0
    assert all(not stage["items"] and not stage["count"] for stage in data["stages"])


def test_separate_platform_and_source_deduplication(workspace):
    db, client = workspace
    db.add_all([
        MonitorTask(id=1, task_type="keyword", target_value="天津聚会"),
        MonitorTask(id=2, task_type="keyword", target_value="团建"),
        MonitorTask(id=3, task_type="video", target_value="short"),
        MonitorTask(id=4, task_type="video", target_value="url/2"),
        radar.SearchWork(checked=datetime(2026, 1, 2), task_id=1, url="url/1"),
        radar.SearchWork(checked=datetime(2026, 1, 2), task_id=1, url="url/2"),
        radar.SearchWork(checked=datetime(2026, 1, 2), task_id=2, url="url/2"),
        radar.AutoSource(task_id=3, owner_id=1, mode="browser", resolved="url/1"),
        lead("alice", "A", "won"), lead("alice", "C", "won", "url/2"),
        lead("alice", "A", platform="xiaohongshu"),
        lead("guest", "B"), lead("guest", "C"), lead("bob", "B", "booked"),
        lead("", "B", source=""),
    ])
    db.commit()
    data = client.get("/api/insights").json()
    assert data["summary"] == dict(customers=6, high=5, reached=2, won=1, priority=3)
    assert len(data["platforms"]) == 2
    tasks = {task["task_id"]: task for task in data["tasks"]}
    assert tasks[1]["customers"] == 4
    assert tasks[1]["priority"] == 1
    assert tasks[2]["customers"] == 1
    assert tasks[2]["high"] == 0
    assert tasks[3]["video"] == "url/1"
    assert tasks[4]["video"] == "url/2"
    # Each clickable cell has the same scope as CRM when filtering.
    for task in tasks.values():
        scope = {"platform": task["platform"]}
        if task["kind"] == "keyword":
            scope["search_task"] = task["task_id"]
        else:
            scope["video"] = task["video"]
        for field, filters in {
            "customers": {}, "high": {"intent_level": "high"},
            "priority": {"intent_level": "high", "status": "pending"},
            "reached": {"status": "reached"}, "won": {"status": "won"},
        }.items():
            items = client.get("/api/leads", params={**scope, **filters}).json()
            assert len(items) == task[field]


def test_board_limits_preview_and_includes_other_stages(workspace):
    db, client = workspace
    db.add_all([lead(str(i), "C") for i in range(8)])
    db.add_all([lead("buyer", "A"), lead("friend", "B", "wechat_added"),
                lead("visitor", "C", "visited"), lead("spam", "C", "invalid")])
    db.commit()
    data = client.get("/api/insights").json()
    assert data["summary"]["reached"] == 2
    assert data["summary"]["won"] == 0
    stages = {item["status"]: item for item in data["stages"]}
    pending = stages["pending"]
    assert pending["count"] == 9
    assert len(pending["items"]) == 3
    first = pending["items"][0]
    assert first["intent"] == "A"
    assert len(first["text"]) == 100
    assert "follow_up_notes" not in first
    assert stages["invalid"]["count"] == stages["visited"]["count"] == 1


def test_legacy_demo_flag_without_private_identifiers(workspace):
    db, client = workspace
    db.add(lead("dy_example", "A", source="https://www.douyin.com/video/74500000000000001"))
    db.commit()
    preview = client.get("/api/insights").json()["stages"][0]["items"][0]
    assert preview["demo"]
    assert "author_id" not in preview and "source_video_url" not in preview
