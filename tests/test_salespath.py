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
