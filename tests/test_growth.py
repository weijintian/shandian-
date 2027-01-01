from test_tasks import workspace,radar
from backend.agents.intent_agent import direct_intent
from backend.agents.reply_agent import _local_response
from backend.agents.industry import store_facts
from backend.operations import rotation,choose,History,keyword_stats,WatchPolicy,ScanMetric
from backend.video_relay import shots,Video
from fastapi import HTTPException
import pytest

def test_selection(workspace):
    _,session=workspace
    h=History(old="1",good="2")
    h.stale=True
    assert choose(["a","b","c"],h)==["a","b","c"]
    with session() as db:
        for _ in range(2):
            db.add(ScanMetric(task_id=1,query="天津 KTV 推荐",read=18,fresh=5,high=1,added=2))
        db.commit()
        stats=keyword_stats(db,1)[1]
        assert stats[0]["high"]==2
        opt=WatchPolicy(cursor=5,expand=True)
        assert rotation("天津 KTV",opt,stats)=="天津 KTV 推荐"
        assert rotation("成都 KTV",opt,stats)=="成都 KTV"

def test_sales_notes(workspace):
    c,session=workspace
    with session() as db:
        for i in (1,2):
            db.add(radar.Lead(id=i,author_name="test",author_id="same",content=str(i),follow_up_notes="旧备注"))
        db.commit()
    for note in ["已沟通","周末再问","周末再问"]:
        assert c.patch("/api/leads/1",json={"follow_up_notes":note}).is_success
    assert [x["body"] for x in c.get("/api/sales/customer/2").json()["notes"]]==["周末再问","已沟通","旧备注"]

def test_ktv_consultation():
    assert direct_intent("今晚六个人能安排吗")["intent_level"]=="A"
    assert direct_intent("别联系了，取消订房")["intent_level"]=="C"
    assert direct_intent("一小时多少")["intent_level"]=="A"
    answer=_local_response("今晚8点六个人有房吗",store_facts(None))
    assert "几位" not in answer and "哪天" not in answer and "核实" in answer
    assert "几点" in _local_response("今晚六个人有房吗",store_facts(None))

def test_video_guidance():
    clips=shots(Video(prompt="迎宾",duration=30,image="portrait"))
    assert all("五官" in c.prompt and c.image=="portrait" for c in clips)
    with pytest.raises(HTTPException):shots(Video(prompt="迎宾",duration=5,venue=1))
