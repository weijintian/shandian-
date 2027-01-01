from datetime import datetime,timedelta
from test_tasks import workspace,radar
from backend import video_relay as video
from backend.public_comments import parse_rows
from types import SimpleNamespace
import asyncio,json,pytest

def test_visible_latest():
    rows=SimpleNamespace(evaluate_all=lambda script:[
        ["old","/user/1","old","3天前"],["new","/user/2","new","1分钟前"]])
    assert parse_rows(rows,"",1)[0]["author_id"]=="2"

def test_alert_lifecycle(workspace):
    client,session=workspace
    with session() as db:
        for i in (1,2):
            db.add(radar.Lead(id=i,author_name="test",author_id="same",content=str(i),intent_level="A"))
            db.add(radar.CommentStamp(lead_id=i,published=datetime.utcnow()-timedelta(minutes=i)))
        db.add(radar.Alert(ref=1,kind="lead"))
        db.commit()
    assert client.get("/api/operations").json()["waiting"]==1
    assert client.get("/api/sales/alerts").json()
    assert client.patch("/api/leads/1",json={"status":"contacted","selected_reply":"draft"}).is_success
    assert not client.get("/api/sales/alerts").json()
    assert not client.get("/api/operations").json()["waiting"]

def test_local_merge(workspace,monkeypatch,tmp_path):
    _,session=workspace
    monkeypatch.setattr(video,"SessionLocal",session)
    monkeypatch.setattr(video,"OUTPUT_DIR",tmp_path)
    parts=["/media/outputs/relay-1-"+x*32+".mp4" for x in "ab"]
    for url in parts:(tmp_path/url.split("/")[-1]).touch()
    with session() as db:
        db.add(video.VideoTask(id=1,mode="relay",scene="分段视频",title="test",status="failed",captions_tags=json.dumps(parts)))
        db.add(video.Job(id=1,owner=1,params="16:9 · 20 秒"))
        db.commit()
    calls=[]
    monkeypatch.setattr(video,"join_video",lambda urls:calls.append(urls) or "/media/outputs/story.mp4")
    async def check():
        with pytest.raises(video.HTTPException):await video.retry_merge(1,SimpleNamespace(id=2))
        await video.retry_merge(1,SimpleNamespace(id=1))
        await asyncio.gather(*video.running)
        with pytest.raises(video.HTTPException):await video.retry_merge(1,SimpleNamespace(id=1))
        with session() as db:
            t=db.get(video.VideoTask,1)
            assert t.status=="completed"
            t.status="processing"
            db.commit()
        video.resume()
        await asyncio.gather(*video.running)
        assert calls==[parts,parts]
    asyncio.run(check())
