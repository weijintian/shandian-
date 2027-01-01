from unittest.mock import Mock

import pytest

from test_tasks import workspace, radar, collector, AUTO, TASKS, draft
from backend.agents.intent_agent import _rule_based_intent


@pytest.mark.parametrize("text,level",[
    ("你在哪上班","C"), ("多少钱一个月工资","C"), ("怎么联系","A"),
    ("6个人能坐下吗","A"), ("今晚还有大包没","A"), ("今晚有房吗","A"),
    ("求个定位","A"), ("我已经订好了","C"), ("位置不错","C"),
])
def test_ktv_classification(text,level):
    assert _rule_based_intent(text)["intent_level"]==level


def test_fresh_alerts_and_sales(workspace,monkeypatch):
    client,session=workspace
    monkeypatch.setattr(radar.settings,"LLM_API_KEY","")
    links=["https://www.douyin.com/video/123456","https://www.douyin.com/video/123457"]
    samples=[
        (0,"u1","今晚6人有房吗？","刚刚"), (1,"u1","多少钱","2分钟前"),
        (1,"u2","地址在哪","2025-01-01T12:30:00+08:00"), (0,"u3","招聘兼职","刚刚"),
        (1,"u4","怎么联系",""), (1,"u5","还有包厢吗","1分钟前"),
        (1,"u6","6个人能坐下吗","10分钟前"), (1,"u7","有房吗","45分钟前"),
        (1,"u8","多少钱","61分钟前"),
    ]
    items=[dict(content=t,author_id=uid,author_name=uid,source_video_url=links[i],commented_at=stamp)
           for i,uid,t,stamp in samples]
    monkeypatch.setattr(collector,"search_comments",Mock(return_value=(links,items,0)))
    tid=client.post(AUTO,json=draft("ktv",terms="")).json()["id"]
    for expected in [9,0]:
        res=client.post(f"{TASKS}/{tid}/run?limit=10")
        assert res.json()["collected"]==expected
    rows=client.get("/api/leads").json()
    alerts=client.get("/api/sales/alerts").json()
    assert len(rows)==8 and len(alerts)==4
    assert {a["title"] for a in alerts}=={"紧急 · u1","紧急 · u5","优先 · u6","高意向 · u7"}
    key=next(x["id"] for x in rows if x["author_name"]=="u1")
    for stage in ["contacted","replied","booked","won"]:
        assert client.patch(f"/api/leads/{key}",json={"status":stage}).is_success
    history=client.get(f"/api/sales/customer/{key}").json()
    assert len(history["changes"])==4 and history["count"]==2
    assert len(client.get("/api/sales/alerts").json())==3
    with session() as db:
        db.query(radar.CommentStamp).update({"published":radar.datetime.utcnow()-radar.timedelta(hours=2)})
        db.commit()
    assert client.get("/api/sales/alerts").json()==[]


def test_parallel_duplicate_blocked(workspace):
    client,session=workspace
    tid=client.post(AUTO,json=draft("ktv")).json()["id"]
    with session() as db:
        other=radar.MonitorTask(platform="douyin",task_type="keyword",target_value="天津市 KTV",city_filter="成都")
        db.add(other)
        db.flush()
        db.add(radar.VideoWatch(task_id=other.id,next_run=radar.datetime.utcnow()))
        db.commit()
    assert client.post(f"{TASKS}/{tid}/watch?enabled=true").status_code==409


@pytest.mark.parametrize("text,level",[
    ("我已经定房了","C"),("哪里上班","C"),("环境不错","C"),("套餐很棒！","C"),("服务很好","C"),
    ("环境不错，今晚能订吗","A"),("怎么定包间","A"),("今晚空包间还有吗","A"),
])
def test_review_vs_request(text,level):
    assert _rule_based_intent(text)["intent_level"]==level


def test_filtered_terms_and_time_summary(workspace,monkeypatch):
    assert radar.match_terms("六个人多少钱","订房， 价格 ")==["多少钱"]
    assert radar.match_terms("今晚能定房吗"," 订房 ")==["定房"]
    assert radar.match_terms("在哪里"," 地址 ")
    assert not radar.match_terms("环境不错","价格，订房")
    client,_=workspace
    url="https://www.douyin.com/video/123456"
    rows=[dict(author_id=str(i),content="环境不错",source_video_url=url,commented_at=t)
          for i,t in enumerate(["刚刚","", "2天前"])]
    monkeypatch.setattr(collector,"search_comments",Mock(return_value=([url],rows,{})))
    tid=client.post(AUTO,json=draft(terms="价格")).json()["id"]
    result=client.post(f"{TASKS}/{tid}/run").json()
    assert result["collected"]==0 and "未进入意向分析" in result["summary"]
    assert result["stats"]["fresh"]==1 and result["stats"]["unknown_time"]==1


def test_recent_only_scan(workspace,monkeypatch):
    client,session=workspace
    source="https://www.douyin.com/video/123456"
    raw=[dict(content="今晚几个人能坐下",author_id=str(i+10),author_name="test",source_video_url=source,commented_at=stamp)
         for i,stamp in enumerate(["刚刚","10分钟前","2小时前",""])]
    monkeypatch.setattr(collector,"search_comments",Mock(return_value=([source],raw,{})))
    tid=client.post(AUTO,json=draft("KTV",minutes=5,recent_minutes=15)).json()["id"]
    assert client.get(TASKS).json()[0]["recent_minutes"]==15
    data=client.post(f"{TASKS}/{tid}/run").json()
    assert data["collected"]==2 and data["stats"]["excluded_time"]==2
    assert len(client.get("/api/leads?recent=5").json())==1
    assert client.post(f"{TASKS}/{tid}/interval?minutes=30&recent_minutes=5").status_code==422
    assert client.post(f"{TASKS}/{tid}/run").json()["collected"]==0


def test_open_only_verified_draft(workspace,monkeypatch):
    client,session=workspace
    monkeypatch.setattr(radar,"SessionLocal",session)
    with session() as db:
        db.add(radar.Lead(author_id="sample",author_name="测试",platform="douyin",source_type="public_video",content="咨询价格"))
        db.commit()
    fake=Mock(return_value={"open":True,"conversation":"draft"})
    monkeypatch.setattr(collector,"open_conversation",fake)
    path="/api/collector/window/conversation"
    assert client.post(path,json={"lead_id":1,"text":"草稿"}).is_success
    fake.assert_called_once_with(1,"sample","测试","草稿")
    assert client.get("/api/leads").json()[0]["status"]=="pending"
    assert client.post(path,json={"lead_id":999}).status_code==422
    assert client.post(path,json={"lead_id":1},headers={"X-User":"3"}).status_code==403


def test_only_network_failures_retry_twice(workspace):
    client,session=workspace
    tid=client.post(AUTO,json=draft("KTV")).json()["id"]
    with session() as db:
        for state in ("verification","login","unknown"):
            assert not radar.network_retry(db,tid,collector.blocked(state))
        for _ in range(2):
            assert radar.network_retry(db,tid,collector.blocked("network_error"))
            radar.record_scan(db,tid,"error","网络连接异常，将按任务间隔自动重试")
            db.commit()
        assert not radar.network_retry(db,tid,collector.blocked("network_error"))
