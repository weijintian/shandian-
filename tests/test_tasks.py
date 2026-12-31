"""Offline task workflow tests, using the real HTTP handlers and a fresh SQLite DB."""
import os
import asyncio
from datetime import datetime, timedelta
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock,ANY

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

for name in ("SECRET_KEY", "ADMIN_PASSWORD", "DOUYIN_WEBHOOK_TOKEN"):
    os.environ.setdefault(name, "task-tests-only")

from backend.auth import get_current_user
from backend.browser_status import HINTS, block_reason
from backend.database import Base, get_db
from backend.models import Lead, MonitorTask, StoreProfile, User
from backend.routers import collector, radar_leads_router as radar
from backend.task_config import search_query

AUTO = "/api/collector/auto"
TASKS = "/api/radar/tasks"
STATUS = "/api/collector/window/status"


def visible_status(state):
    """Mock only the UI inspected on the worker, not the guard or HTTP handlers."""
    display = collector.display
    display.current.side_effect = HTTPException(409, "其他管理员使用中") if state == "busy" else None
    display.current.return_value = None if state == "closed" else SimpleNamespace(
        url="https://www.douyin.com/", is_closed=lambda:False, evaluate=lambda _:state,
        query_selector_all=lambda _:[],
    )


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    # No connection to the running app, live accounts, or external collectors.
    monkeypatch.setattr(radar.settings, "DOUYIN_COLLECTOR_URL", "")
    monkeypatch.setattr(collector, "display", Mock(owner=None,preview_active=False))
    visible_status("logged_in")
    engine = create_engine(f"sqlite:///{tmp_path}/tasks.sqlite")
    session = sessionmaker(engine, autoflush=False)
    Base.metadata.create_all(engine)
    with session() as db:
        db.add(StoreProfile(city="成都", llm_api_key=""))
        for uid, role in ((1, "admin"), (2, "admin"), (3, "staff")):
            db.add(User(id=uid, username=f"user{uid}", display_name=f"操作员{uid}",
                        role=role, password_hash="unused"))
        db.commit()

    app = FastAPI()
    app.include_router(radar.router)
    app.include_router(collector.router)

    def test_db():
        with session() as db:
            yield db

    def user(request: Request):
        with session() as db:
            return db.get(User, int(request.headers.get("X-User", "1")))

    @app.middleware("http")
    async def local_host(request, call_next):
        request.scope["client"] = ("127.0.0.1", 1234)
        return await call_next(request)

    app.dependency_overrides[get_db] = test_db
    app.dependency_overrides[get_current_user] = user
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin":"http://127.0.0.1"}) as client:
        yield client, session
    engine.dispose()


def draft(text="聚会", city="天津", **kw):
    return {"mode":"browser", "kind":"keyword", "text":text,
            "city_filter":city, "enabled":False, **kw}


def test_city_and_edit(workspace):
    client, _ = workspace
    tn = client.post(AUTO, json=draft("ktv", minutes=10)).json()
    assert tn["search_query"] == "天津 ktv"
    assert not tn["auto"]
    cd = client.post(AUTO, json=draft("KTV", city="")).json()
    assert cd["id"] != tn["id"]
    assert cd["search_query"] == "成都 KTV"
    assert client.post(AUTO, json=draft("KTV", minutes=60)).status_code == 409
    assert client.post(AUTO, json=draft("KTV", "成都", task_id=tn["id"])).status_code == 409
    assert client.post(AUTO, json=draft("天津KTV", task_id=cd["id"], terms="价格")).status_code==409
    assert search_query("天津ktv","成都")=="天津ktv"
    result = client.post(AUTO, json=draft("天津商务KTV", task_id=cd["id"], terms="价格"))
    assert result.json()["search_query"] == "天津商务KTV"
    assert search_query("天津 美食", "天津市") == "天津 美食"
    items = client.get(TASKS).json()
    assert len(items) == 2 and items[1]["minutes"] == 10
    assert items[0]["city_filter"] == "天津" and items[0]["terms"] == "价格"
    assert items[0]["state"] == "paused" and items[0]["owner_name"] == "操作员1"
    assert items[0]["can_manage"] and not items[0]["can_takeover"]
    collector.display.navigate.assert_not_called()


def test_unsupported_and_invalid_requests(workspace):
    client, _ = workspace
    for p in ("xiaohongshu", "kuaishou", "other"):
        assert client.post(TASKS, json={"platform":p,"target_value":"test"}).status_code == 422
        assert client.post(AUTO, json=draft(platform=p)).status_code == 422
    for body in (draft(" "), draft("https://example.com"), draft(minutes=1), draft(mode="api")):
        assert client.post(AUTO, json=body).status_code == 422
    assert client.post(AUTO, json=draft(), headers={"X-User":"3"}).status_code == 403
    assert client.get(TASKS).json() == []


def test_takeover_requires_admin_and_confirmation(workspace, monkeypatch):
    client, session = workspace
    tid = client.post(AUTO, json=draft()).json()["id"]
    base = f"{TASKS}/{tid}"
    assert client.post(base+"/watch?enabled=true").json()["auto"]
    collector.display.owner = 1
    payload = {"expected_owner_id":1, "confirm":True}
    client.headers["X-User"] = "3"
    assert client.post(base+"/takeover", json=payload).status_code == 403
    client.headers["X-User"] = "2"
    before = client.get(TASKS).json()[0]
    assert not before["can_manage"] and before["can_takeover"] and before["state"] == "scheduled"
    assert client.post(base+"/run").status_code == 403
    assert client.post(base+"/watch?enabled=false").status_code == 403
    assert client.post(AUTO, json=draft(enabled=True)).status_code == 403
    assert client.delete(base).status_code == 403
    assert client.post(base+"/takeover", json={**payload,"confirm":False}).status_code == 422
    assert client.post(base+"/takeover", json={**payload,"expected_owner_id":3}).status_code == 409
    assert client.post(base+"/takeover", json=payload, headers={"Origin":"http://example.com"}).status_code == 403
    collector.display.stop.assert_not_called()
    result = client.post(base+"/takeover", json=payload)
    assert result.status_code == 200 and not result.json()["auto"]
    collector.display.stop.assert_called_once()
    collector.display.navigate.assert_not_called()
    assert client.post(base+"/takeover",json=payload).status_code == 409
    after = client.get(TASKS).json()[0]
    assert after["state"] == "paused" and after["owner_id"] == 2 and after["can_manage"]
    assert not after["auto"] and not after["next_run"] and not after["last_attempt_at"]
    assert client.get("/api/radar/history").json()[0]["outcome"] == "transfer"
    assert client.post(base+"/run",headers={"X-User":"1"}).status_code == 403
    with session() as db:
        event = db.query(radar.TaskTransfer).one()
        assert (event.task_id, event.from_owner_id, event.to_owner_id) == (tid,1,2)
    # The next scan uses the new owner's isolated Chrome profile.
    search = Mock(side_effect=HTTPException(428,"需要登录"))
    monkeypatch.setattr(collector, "search_comments", search)
    visible_status("closed")
    assert client.post(base+"/run").status_code == 428
    search.assert_not_called()
    visible_status("logged_in")
    assert client.post(base+"/run").status_code == 428
    search.assert_called_once_with(2,"天津 聚会",6,{},ANY)


def test_takeover_respects_other_active_windows(workspace):
    client, _ = workspace
    for text in ("聚会", "团建"):
        tid = client.post(AUTO, json=draft(text)).json()["id"]
        assert client.post(f"{TASKS}/{tid}/watch?enabled=true").status_code == 200
    collector.display.owner = 1
    r = client.post(f"{TASKS}/{tid}/takeover", headers={"X-User":"2"},
                    json={"expected_owner_id":1,"confirm":True})
    assert r.status_code == 200
    collector.display.stop.assert_not_called()


def test_verification_pause_manual_scan_and_resume(workspace, monkeypatch):
    client, _ = workspace
    tid = client.post(AUTO, json=draft(terms="价格")).json()["id"]
    base = f"{TASKS}/{tid}"
    assert client.post(base+"/watch?enabled=true").status_code == 200
    search = Mock(side_effect=HTTPException(428,"需要登录"))
    monkeypatch.setattr(collector,"search_comments",search)
    assert client.post(base+"/run").status_code == 428
    t = client.get(TASKS).json()[0]
    assert t["state"] == "verification" and t["last_outcome"] == "hold" and not t["auto"]
    assert t["last_result"] == "需要登录" and t["last_attempt_at"].endswith("Z")
    assert client.get("/api/sales/alerts").json()[0]["kind"] == "hold"
    video = "https://www.douyin.com/video/123456"
    search.side_effect = None
    # No matching rows, so no AI service should be called.
    search.return_value = [video], [{"source_video_url":video,"content":"你好"}], 0
    assert client.post(base+"/run").json()["collected"] == 0
    t = client.get(TASKS).json()[0]
    assert t["state"] == "paused" and not t["auto"]
    assert t["last_outcome"] == "ok" and "读取 1 条" in t["last_result"]
    assert client.get("/api/sales/alerts").json() == []
    assert client.post(base+"/watch?enabled=true").json()["auto"]
    assert client.get(TASKS).json()[0]["state"] == "scheduled"
    search.side_effect = HTTPException(422,"未读到评论")
    assert client.post(base+"/run").status_code == 422
    t = client.get(TASKS).json()[0]
    assert t["state"] == "error" and t["auto"]
    assert client.post(base+"/watch?enabled=false").status_code == 200
    assert client.get(TASKS).json()[0]["last_result"] == "未读到评论"


def test_preserve_historical_attribution(workspace):
    client, session = workspace
    tid = client.post(AUTO, json=draft()).json()["id"]
    with session() as db:
        db.get(MonitorTask,tid).total_leads = 2
        db.commit()
    assert client.post(AUTO, json=draft(city="成都",task_id=tid)).status_code == 409
    assert client.post(AUTO, json=draft(text="团建",task_id=tid)).status_code == 409
    assert client.post(AUTO, json=draft(minutes=60,task_id=tid)).status_code == 200
    task = client.get(TASKS).json()[0]
    assert task["minutes"] == 60 and task["search_query"] == "天津 聚会"


def test_dashboard_dynamic_industry_tags_and_channels(workspace):
    client, session = workspace
    assert client.get("/api/dashboard/stats").json()["scene_distribution"] == {}
    with session() as db:
        for uid, tags, score in (("u1","体验课,体验课，报价、排课",95), ("u1","错误低分标签",5),
                                 ("u2","体验课;少儿；成人",84), ("u3","私教,团体,报价",70)):
            db.add(Lead(author_id=uid, author_name="示例", content="测试", scene_tags=tags,
                        intent_score=score, intent_level="B", platform="xiaohongshu"))
        db.commit()
    data = client.get("/api/dashboard/stats").json()
    assert data["total_leads"] == 3
    tags = data["scene_distribution"]
    assert len(tags) == 6 and tags["体验课"] == 2 and tags["报价"] == 2
    assert "错误低分标签" not in tags
    channels = {item["key"]:item for item in data["platforms"]}
    assert channels["xiaohongshu"]["status"] == "授权导入"
    assert channels["xiaohongshu"]["leads"] == 3
    assert channels["douyin"]["status"] == "浏览器 / 公开作品"
    with session() as db:
        db.query(StoreProfile).one().douyin_collector_url = "https://example.invalid/collector"
        db.commit()
    assert client.get("/api/dashboard/stats").json()["platforms"][0]["status"] == "授权采集"


def test_keyword_ingestion_through_model_and_dedup(workspace, monkeypatch):
    """Exercise keyword → authorized rows → AI → CRM and repeated scans offline."""
    client, session = workspace
    video = "https://www.douyin.com/video/123456"
    comment = {"source_video_url":video, "author_name":"顾客", "author_id":"known_id",
               "content":"今晚多少钱", "commented_at":"刚刚"}
    calls = []

    async def analyze(content, **kw):
        calls.append(content)
        return dict(intent_level="A",intent_score=91,scene_tags="询价",extracted_needs="今晚",ai_reason="询问价格")

    async def reply(**kw):
        return [{"style":"客服", "text":"请问几位？"}]

    monkeypatch.setattr(collector,"search_comments",Mock(return_value=([video],[comment,comment],0)))
    monkeypatch.setattr(radar,"analyze_lead_intent",analyze)
    monkeypatch.setattr(radar,"generate_anti_ban_replies",reply)
    tid = client.post(AUTO, json=draft("聚餐",terms="多少钱")).json()["id"]
    endpoint = f"{TASKS}/{tid}/run"
    assert client.post(endpoint).json()["high_intent"] == 1
    assert client.post(endpoint).json()["collected"] == 0
    assert calls == ["今晚多少钱"]
    assert client.get(TASKS).json()[0]["total_leads"] == 1
    row, = client.get("/api/leads", params={"search_task":tid}).json()
    assert row["commented_at"] and row["selected_reply"] == "请问几位？"
    assert client.get("/api/sales/alerts").json()[0]["kind"] == "lead"


def test_other_channels_and_empty_batches_are_not_routed_as_douyin(workspace):
    client, _ = workspace
    for items in ([],[dict(platform="xiaohongshu",author_name="来访",content="询价")]):
        assert client.post("/api/leads/import",json={"items":items}).status_code == 422
    assert client.get("/api/leads").json()==[]


@pytest.mark.parametrize("state",["closed","login","verification","unknown","network_error","busy","preview_active"])
def test_browser_gate_covers_every_manual_start(workspace, monkeypatch, state):
    client, _ = workspace
    collector.display.preview_active = state == "preview_active"
    visible_status("logged_in" if collector.display.preview_active else state)
    status = client.post(STATUS, json={}).json()
    assert status["preview_active"] == collector.display.preview_active
    if state != "preview_active":
        assert not status["ready"] and status["login_state"] == state
        assert status["hint"] == HINTS[state]

    def rejected(response):
        assert response.status_code == 428
        assert response.headers["X-Collector-State"] == state
        assert response.json()["detail"] == HINTS[state]

    rejected(client.post(AUTO,json=draft(enabled=True)))
    assert client.get(TASKS).json() == []
    tid = client.post(AUTO,json=draft()).json()["id"]
    rejected(client.post(AUTO,json=draft(task_id=tid,enabled=True)))
    search = Mock()
    monkeypatch.setattr(collector,"search_comments",search)
    for suffix in ("watch?enabled=true","run"):
        rejected(client.post(f"{TASKS}/{tid}/{suffix}"))
        task, = client.get(TASKS).json()
        if state in ("busy", "preview_active", "checking"):
            assert not task["auto"] and task["state"] == "paused"
            assert not task["block_reason"] and not task["last_outcome"]
            assert not client.get("/api/sales/alerts").json()
            continue
        assert not task["auto"] and task["state"] == "verification"
        assert task["block_reason"] == state
        assert task["last_outcome"] == "hold"
        assert task["result"] == HINTS[state]
    search.assert_not_called()
    collector.display.navigate.assert_not_called()
    collector.display.ensure.assert_not_called()
    collector.display.preview_active = False
    visible_status("logged_in")
    assert client.post(STATUS,json={}).json()["ready"]
    assert client.post(f"{TASKS}/{tid}/watch?enabled=true").json()["auto"]
    task, = client.get(TASKS).json()
    assert task["block_reason"] == "" and task["state"] == "scheduled"


def test_no_browser_required_for_api_or_drafts(workspace, monkeypatch):
    client, session = workspace
    visible_status("closed")
    collector.display.preview_active = True
    client.post(AUTO,json=draft())
    with session() as db:
        db.query(StoreProfile).one().douyin_collector_url = "https://example.invalid"
        db.commit()

    async def authorized_rows(**kw):
        return []

    monkeypatch.setattr(radar,"get_adapter",lambda _:SimpleNamespace(collect_comments=authorized_rows))
    result = client.post(AUTO,json=draft("体验课",mode="api",enabled=True)).json()
    assert result["auto"]
    assert client.post(f"{TASKS}/{result['id']}/watch?enabled=true").json()["auto"]
    assert client.post(f"{TASKS}/{result['id']}/run").json()["mode"] == "授权采集服务"
    collector.display.current.assert_not_called()
    collector.display.navigate.assert_not_called()


def test_preview_permits_only_status(workspace):
    client, _ = workspace
    collector.display.preview_active = True
    status = client.post(STATUS, json={}).json()
    assert status["preview_active"] and status["login_state"] == "logged_in"
    for action in ("view", "open", "close", "read", "search"):
        r = client.post("/api/collector/window/"+action, json={"text":"运动"} if action=="search" else {})
        assert r.status_code == 428
        assert r.headers["X-Collector-State"] == "preview_active"
    collector.display.stop.assert_not_called()
    collector.display.navigate.assert_not_called()


def test_work_page_network_failure(workspace):
    tab = Mock(url="chrome-error://chromewebdata/")
    tab.is_closed.return_value = False
    tab.goto.side_effect = TimeoutError()
    with pytest.raises(HTTPException) as error:
        collector.load_work_page(tab,"https://example.invalid")
    assert error.value.status_code == 428
    assert error.value.headers["X-Collector-State"] == "network_error"
    tab.close.assert_called_once()


def test_legacy_hold_reasons():
    assert block_reason("等待抖音登录验证，已暂停") == "login"
    assert block_reason("抖音要求验证，已暂停") == "verification"
    assert block_reason("") == "unknown"


def test_scheduler_pauses_during_preview_then_rechecks(workspace,monkeypatch):
    client, session = workspace
    tid = client.post(AUTO, json=draft(enabled=True)).json()["id"]
    with session() as db:
        due = db.get(radar.VideoWatch,tid).next_run

    # Run exactly one scheduler pass with the temporary DB at a time.
    monkeypatch.setattr(radar,"SessionLocal",session)
    async def end_pass(_):
        raise asyncio.CancelledError()
    monkeypatch.setattr(radar, "_wait_for_work", end_pass)
    def poll_once():
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(radar.poll_videos())

    collector.display.preview_active = True
    poll_once()
    with session() as db:
        assert db.get(radar.VideoWatch,tid).next_run == due
        assert db.query(radar.ScanLog).count()==0
    collector.display.preview_active = False
    visible_status("verification")
    poll_once()
    task, = client.get(TASKS).json()
    assert task["block_reason"]=="verification" and not task["auto"]
    collector.display.ensure.assert_not_called()


@pytest.mark.parametrize("state",["closed","unknown"])
def test_existing_schedule_can_reopen_or_run_without_visible_menu(workspace,monkeypatch,state):
    client, session = workspace
    tid = client.post(AUTO,json=draft(enabled=True,terms="价格")).json()["id"]
    visible_status(state)
    url = "https://www.douyin.com/video/123456"
    search = Mock(return_value=([url],[dict(source_video_url=url,content="你好")],0))
    monkeypatch.setattr(collector,"search_comments",search)
    with session() as db:
        result = asyncio.run(radar.scan_video(tid,6,db,scheduled=True))
    assert result["ok"] and result["collected"]==0
    search.assert_called_once_with(1,"天津 聚会",6,{},ANY)


def test_desktop_owner_and_staff(workspace,monkeypatch):
    client, _=workspace
    monkeypatch.setenv("COLLECTOR_DESKTOP_UID","1")
    result=client.post(STATUS,json={}).json()
    assert result["desktop"] is True and result["ready"]
    assert "desktop" not in client.post(STATUS,json={},headers={"X-User":"2"}).json()
    assert client.post(STATUS,json={},headers={"X-User":"3"}).status_code==403
    monkeypatch.delenv("COLLECTOR_DESKTOP_UID")
    assert "desktop" not in client.post(STATUS,json={}).json()


def test_desktop_exclusive_and_no_screenshot(monkeypatch):
    from backend.routers import live_preview as live
    from backend.embedded import Display
    monkeypatch.setenv("COLLECTOR_DESKTOP_UID","1")
    screen=Display()
    screen.owner=1
    screen.desktop=Mock()
    monkeypatch.setattr(live,"display",screen)
    with pytest.raises(HTTPException):
        live.Preview(1).claim()
    with pytest.raises(HTTPException):
        screen.capture(1)
    with pytest.raises(HTTPException):
        live.DesktopLease(2).claim()
    page=Mock()
    monkeypatch.setattr(screen,"current",lambda uid:page)
    owner=live.DesktopLease(1)
    owner.claim()
    assert screen.preview_active and screen.preview is owner
    with pytest.raises(HTTPException):
        live.DesktopLease(1).claim()
    owner.end()
    assert not screen.preview_active
    page.screenshot.assert_not_called()


def test_missing_private_display_directory_is_fail_closed(tmp_path):
    from backend.desktop import Desktop
    with pytest.raises(HTTPException) as exc:
        Desktop(tmp_path).start()
    assert exc.value.status_code==503


@pytest.mark.parametrize("state", ["busy", "preview_active", "checking"])
def test_temporary_manual_block_keeps_running_and_paused_tasks(workspace, monkeypatch, state):
    client, _ = workspace
    active = client.post(AUTO, json=draft(enabled=True)).json()["id"]
    paused = client.post(AUTO, json=draft("婚礼")).json()["id"]
    visible_status("verification")
    assert client.post(f"{TASKS}/{paused}/watch?enabled=true").status_code == 428
    before = client.get(TASKS).json()
    history = client.get("/api/radar/history").json()
    alerts = client.get("/api/sales/alerts").json()

    async def busy(*args, **kwargs):
        raise HTTPException(428, "请稍候", headers={"X-Collector-State": state})

    monkeypatch.setattr(collector, "check_browser", busy)
    for tid in (active, paused):
        for action in ("watch?enabled=true", "run"):
            response = client.post(f"{TASKS}/{tid}/{action}")
            assert response.status_code == 428 and response.headers["X-Collector-State"] == state
        assert client.post(AUTO, json=draft("改动", task_id=tid, enabled=True)).status_code == 428
    assert client.get(TASKS).json() == before
    assert client.get("/api/radar/history").json() == history
    assert client.get("/api/sales/alerts").json() == alerts


@pytest.mark.parametrize("state", ["busy", "preview_active", "checking"])
def test_schedule_retries_temporary_block_without_alerts(workspace, monkeypatch, state):
    client, session = workspace
    task_id = client.post(AUTO, json=draft(enabled=True, minutes=30, terms="报价")).json()["id"]
    monkeypatch.setattr(radar, "SessionLocal", session)
    video = "https://www.douyin.com/video/123456"
    search = Mock(side_effect=[
        HTTPException(428, "暂忙", headers={"X-Collector-State": state}),
        ([video], [{"source_video_url":video, "content":"好"}], 0),
    ])
    monkeypatch.setattr(collector, "search_comments", search)

    async def one_pass(_):
        raise asyncio.CancelledError()

    monkeypatch.setattr(radar, "_wait_for_work", one_pass)
    before = datetime.utcnow()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(radar.poll_videos())
    with session() as db:
        watch = db.get(radar.VideoWatch, task_id)
        assert before+timedelta(seconds=20) <= watch.next_run <= datetime.utcnow()+timedelta(seconds=20)
        assert "重试" in watch.result
        assert db.query(radar.ScanLog).count() == db.query(radar.Alert).count() == 0
        watch.next_run = datetime.utcnow()
        db.commit()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(radar.poll_videos())
    with session() as db:
        assert db.get(radar.VideoWatch, task_id).next_run >= before + timedelta(minutes=30)
        assert db.query(radar.ScanLog).one().outcome == "ok"
        assert db.query(radar.Alert).count() == 0
    assert search.call_count == 2


def test_start_wakes_single_scheduler_after_commit_and_manual_scan_wins(workspace, monkeypatch):
    client, session = workspace
    monkeypatch.setattr(radar, "SessionLocal", session)
    monkeypatch.setattr(radar, "scan_lock", asyncio.Lock())
    waiting = Queue()
    wait = radar._wait_for_work

    async def wait_for_signal(wake):
        waiting.put(True)
        await wait(wake)

    monkeypatch.setattr(radar, "_wait_for_work", wait_for_signal)
    video = "https://www.douyin.com/video/123456"
    search = Mock(return_value=([video], [{"source_video_url":video, "content":"好"}], 0))
    monkeypatch.setattr(collector, "search_comments", search)
    other = client.post(AUTO, json=draft("别人的任务"), headers={"X-User":"2"}).json()["id"]
    task = client.portal.start_task_soon(radar.poll_videos)
    try:
        assert waiting.get(timeout=3)
        tid = client.post(AUTO, json=draft(enabled=True, terms="报价")).json()["id"]
        assert waiting.get(timeout=3)
        assert search.call_count == 1
        assert client.post(f"{TASKS}/{tid}/watch?enabled=false").status_code == 200
        assert client.post(f"{TASKS}/{tid}/watch?enabled=true").status_code == 200
        assert waiting.get(timeout=3)
        assert search.call_count == 2

        async def simultaneous_manual_scan():
            # Simulate a due task queued behind a manual scan. The scheduler
            # must recheck the due time after acquiring the same lock.
            async with radar.scan_lock:
                with session() as db:
                    radar.set_watch(db, tid, True)
                    assert not radar._scheduler_wakeup.is_set()
                    db.commit()
                    assert radar._scheduler_wakeup.is_set()
                    await asyncio.sleep(.03)
                    db.get(radar.VideoWatch, tid).next_run = datetime.utcnow() + timedelta(minutes=5)
                    db.commit()

        client.portal.call(simultaneous_manual_scan)
        assert waiting.get(timeout=3)
        assert search.call_count == 2
        with session() as db:
            assert db.get(radar.VideoWatch, other) is None
            assert db.query(radar.ScanLog).count() == 2
            assert db.get(radar.AutoSource, other).owner_id == 2
    finally:
        task.cancel()


def test_scheduler_timeout_fallback(monkeypatch):
    assert radar.POLL_SECONDS == 20
    monkeypatch.setattr(radar, "POLL_SECONDS", .02)
    asyncio.run(asyncio.wait_for(radar._wait_for_work(asyncio.Event()), timeout=1))


def test_restart_does_not_revive_legacy_busy_rows_or_raise_new_alerts(workspace, monkeypatch):
    client, session = workspace
    busy = client.post(AUTO, json=draft()).json()["id"]
    held = client.post(AUTO, json=draft("验证待办")).json()["id"]
    with session() as db:
        db.add(radar.VideoWatch(task_id=busy, next_run=datetime.max, result=HINTS["busy"]))
        db.add(radar.VideoWatch(task_id=held, next_run=datetime.max, result=HINTS["verification"]))
        db.commit()

    async def end_pass(_):
        raise asyncio.CancelledError()

    monkeypatch.setattr(radar, "SessionLocal", session)
    monkeypatch.setattr(radar, "_wait_for_work", end_pass)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(radar.poll_videos())
    with session() as db:
        assert db.get(radar.VideoWatch, busy).next_run == datetime.max
        assert db.query(radar.Alert).one().ref == held
        assert db.query(radar.ScanLog).count() == 0


def test_trial_error_is_not_a_login_hold(workspace,monkeypatch):
    client, session = workspace
    tid = client.post(AUTO,json=draft()).json()["id"]
    url = f"{TASKS}/{tid}/run"
    visible_status("verification")
    assert client.post(url).status_code == 428
    visible_status("logged_in")
    failure = "搜索页未显示可读取的作品链接"
    search=Mock(side_effect=HTTPException(422, failure))
    monkeypatch.setattr(collector, "search_comments", search)
    assert client.post(url).status_code == 422
    task, = client.get(TASKS).json()
    assert task["state"]=="error" and not task["auto"]
    assert task["last_result"]==failure and not task["block_reason"]
    assert task["last_outcome"]=="error" and not task["next_run"]
    assert search.call_count==1


def test_state_timeout_is_transient_not_logged_out(workspace,monkeypatch):
    import time
    client, _=workspace
    tid=client.post(AUTO,json=draft()).json()["id"]
    before=client.get(TASKS).json()
    monkeypatch.setattr(collector,"STATE_TIMEOUT",.01)
    monkeypatch.setattr(collector,"current_state",lambda uid: time.sleep(.08))
    response=client.post(STATUS,json={}).json()
    assert response["login_state"]=="checking" and not response["ready"]
    refused=client.post(f"{TASKS}/{tid}/run")
    assert refused.status_code==428 and refused.headers["X-Collector-State"]=="checking"
    assert client.get(TASKS).json()==before
    assert client.get("/api/radar/history").json()==[]


def test_late_verification_stops_search_before_comments(workspace, monkeypatch):
    client, _=workspace
    tid=client.post(AUTO,json=draft()).json()["id"]
    tab=collector.display.ensure.return_value.new_page.return_value
    tab.is_closed.return_value=False
    tab.url="https://www.douyin.com/search/test"
    tab.evaluate.return_value={"links":[f"https://www.douyin.com/video/12345{i}" for i in range(3)]}
    # Login preflight succeeds. A verification notice replaces a loading page
    # between the last link read and the final search check.
    def detect(p):
        if p is not tab: return "logged_in"
        if tab.evaluate.call_count>=1: return "verification"
        return "unknown"
    monkeypatch.setattr(collector,"detect_page",detect)
    read=Mock()
    monkeypatch.setattr(collector,"auto_read",read)
    r=client.post(f"{TASKS}/{tid}/run")
    assert r.status_code==428 and r.headers["X-Collector-State"]=="verification"
    collector.display.focus.assert_called_once_with(tab)
    tab.close.assert_not_called()
    tab.mouse.wheel.assert_not_called()
    read.assert_not_called()
    task,=client.get(TASKS).json()
    assert not task["auto"] and task["block_reason"]=="verification"
