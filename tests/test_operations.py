import asyncio
import sqlite3
import secrets
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from test_tasks import workspace,radar,collector,Mock,draft,AUTO,TASKS
from backend.operations import backup_database,choose,History
from backend.auth import hash_password,verify_password,legacy_password,create_access_token,get_current_user
from fastapi import HTTPException
import pytest


def test_work_rotation():
    h=History(old="1",good="2")
    h.featured=["good"]
    assert choose(["new","extra","third"],h)==["new","good","old"]


def test_staff_control_and_followup(workspace,monkeypatch):
    client,session=workspace
    monkeypatch.setattr(radar,"SessionLocal",session)
    monkeypatch.delenv("SALES_WECOM_WEBHOOK",raising=False)
    with session() as db:
        db.add_all([radar.Lead(author_name="demo",source_type="demo",content="test"),
                    radar.Lead(author_name="assigned",content="test",assigned_to_id=2),
                    radar.Lead(author_name="new",content="test")])
        db.commit()
    client.headers["X-User"]="3"
    assert client.get("/api/leads/export").status_code==403
    assert client.get("/api/leads/2/claim").status_code!=200
    assert client.post("/api/leads/2/claim").status_code in (403,404,409)
    assert client.patch("/api/leads/2",json={"status":"won"}).status_code==404
    assert client.get("/api/sales/customer/2").status_code==404
    assert [x["id"] for x in client.get("/api/leads").json()]==[3]
    assert client.post("/api/leads/3/claim").is_success
    assert client.patch("/api/leads/3",json={"assigned_to_id":2}).status_code==403
    endpoint="/api/sales/customer/3"
    assert client.post(endpoint+"/plan",json={"due":(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}).is_success
    with session() as db:
        db.get(radar.Follow,3).due=datetime.utcnow()-timedelta(seconds=3)
        db.commit()
    for i in range(2):asyncio.run(radar.notice_pass(SimpleNamespace()))
    assert [x["kind"] for x in client.get("/api/sales/alerts").json()]==["follow"]
    assert client.patch("/api/leads/3",json={"status":"won"}).is_success
    assert client.post(endpoint+"/plan",json={"cents":12800}).is_success
    assert client.get("/api/operations").json()["cents"]==12800
    assert not client.get("/api/sales/alerts").json()


def test_backup_and_restore(tmp_path):
    path=tmp_path/"db.sqlite"
    db=sqlite3.connect(path)
    db.execute("create table sample(id integer)")
    db.execute("insert into sample values(42)")
    db.commit()
    db.close()
    for i in range(10):dest=backup_database(path,datetime(2026,1,1)+timedelta(days=i))
    assert len(list(dest.parent.glob("*.sqlite")))==7
    restored=sqlite3.connect(dest)
    assert restored.execute("select id from sample").fetchone()==(42,)
    restored.close()


def test_password_revision(workspace):
    _,session=workspace
    pwd=secrets.token_urlsafe(18)
    assert verify_password(pwd,legacy_password(pwd))
    with session() as db:
        user=db.get(radar.User,1)
        user.password_hash=hash_password(pwd)
        db.commit()
        token=create_access_token(user.id,user.username,user.role,user.password_hash)
        auth=SimpleNamespace(credentials=token)
        assert get_current_user(auth,db).id==1
        user.password_hash=hash_password(secrets.token_urlsafe(18))
        db.commit()
        with pytest.raises(HTTPException):get_current_user(auth,db)


def test_rotation_and_stale(workspace,monkeypatch):
    client,session=workspace
    url="https://www.douyin.com/video/123456"
    scan=Mock(return_value=([url],[dict(source_video_url=url,content="问价格",author_id="u")],{}))
    monkeypatch.setattr(collector,"search_comments",scan)
    tid=client.post(AUTO,json=draft("KTV",expand=True)).json()["id"]
    for i in range(3):
        assert client.post(f"{TASKS}/{tid}/run").is_success
    assert [c.args[1] for c in scan.call_args_list]==["天津 KTV","天津 KTV 推荐","天津 KTV 生日聚会"]
    assert client.get("/api/sales/alerts").json()[0]["kind"]=="stale"
    data=client.get("/api/operations").json()
    assert (data["read"],data["added"],data["duplicates"])==(3,1,2)
