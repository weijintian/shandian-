from test_tasks import workspace,radar,AUTO,TASKS
from datetime import datetime,timedelta
from backend.routers import video_router
from backend.video_relay import VideoTask,Job
from types import SimpleNamespace
import pytest
from fastapi import HTTPException

def test_due_queue(workspace):
    c,session=workspace
    with session() as db:
        for i in range(1,5):
            db.add(radar.Lead(id=i,author_name=str(i),content="test",assigned_to_id=2 if i==3 else 3,status="won" if i==4 else "pending"))
            db.add(radar.Follow(lead_id=i,due=datetime.utcnow()-timedelta(hours=i)))
        db.commit()
    c.headers["X-User"]="3"
    assert c.get("/api/operations").json()["due"]==2
    assert [t["id"] for t in c.get("/api/leads?status=due").json()]==[2,1]
    assert c.post("/api/sales/customer/2/plan",json={"due":None}).is_success
    assert c.get("/api/operations").json()["due"]==1

def test_schedule_gap(workspace):
    c,session=workspace
    req=dict(kind="keyword",text="测试KTV",mode="browser",enabled=False,minutes=5,recent_minutes=5)
    i=c.post(AUTO,json=req).json()["id"]
    assert c.post(f"{TASKS}/{i}/interval?minutes=15").status_code==422
    req.update(task_id=i,minutes=15,recent_minutes=None)
    assert c.post(AUTO,json=req).status_code==422
    assert c.post(f"{TASKS}/{i}/interval?minutes=15&recent_minutes=30").is_success

def test_video_owner(workspace):
    _,session=workspace
    with session() as db:
        db.add(VideoTask(id=1,title="test",mode="relay",status="failed"))
        db.add(Job(id=1,owner=1,model="test",params="16:9 · 20 秒"))
        db.commit()
        user=SimpleNamespace(role="staff",id=3)
        card=video_router.list_video_tasks(user,db)[0]
        assert not card["can_delete"] and not card["can_merge"]
        with pytest.raises(HTTPException) as e:video_router.delete_video_task(1,user,db)
        assert e.value.status_code==403
        assert video_router.delete_video_task(1,SimpleNamespace(role="staff",id=1),db)["ok"]
