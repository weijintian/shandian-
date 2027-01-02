from test_tasks import workspace,collector,radar,Mock,draft,AUTO,TASKS
from backend.operations import History,prioritize,rotation,WatchPolicy,WorkActivity

def test_rotation_cooldown():
    assert "塘沽" in rotation("天津ktv",WatchPolicy(cursor=6,expand=True))
    assert "滨海新区" in rotation("天津ktv",WatchPolicy(cursor=7,expand=True))
    assert "开发区" in rotation("天津ktv",WatchPolicy(cursor=8,expand=True))
    h=History(old="1",warm="2")
    h.cooling={"old"}
    h.active=["warm"]
    assert prioritize(["old","a","b"],["old","a","b"],h)==["a","b","warm"]

def test_new_customer_once(workspace,monkeypatch):
    c,session=workspace
    url="https://www.douyin.com/video/123456"
    scan=Mock(return_value=([url],[dict(source_video_url=url,author_id="testuser",content="今晚有房吗",commented_at="刚刚")],{}))
    monkeypatch.setattr(collector,"search_comments",scan)
    i=c.post(AUTO,json=draft("KTV",expand=True)).json()["id"]
    for _ in range(2):assert c.post(f"{TASKS}/{i}/run").is_success
    op=c.get("/api/operations").json()
    assert op["hourly"]==1 and op["mean_seconds"] is not None
    lead=c.get("/api/leads").json()[0]
    assert c.patch("/api/leads/"+str(lead["id"]),json={"status":"won"}).is_success
    scores=next(x for x in c.get(TASKS).json() if x["id"]==i)["keywords"]
    assert sum(x["customers"] for x in scores)==1
    assert max(x["rate"] or 0 for x in scores)==100
    with session() as db:assert db.get(WorkActivity,(i,url)).quiet==1
