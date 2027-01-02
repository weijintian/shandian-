from backend.operations import History,prioritize

def test_active_volume_and_discovery():
    from backend.operations import WorkActivity,WorkVolume,rank_activity
    from datetime import datetime,timedelta
    now=datetime.utcnow()
    def work(url,minutes,quiet=0):
        return WorkActivity(url=url,checked=now-timedelta(minutes=6),newest=now-timedelta(minutes=minutes),quiet=quiet)
    works=[work("cold",1500),work("quiet",8,2),work("small",7),work("popular",8),work("old",120)]
    volumes={url:WorkVolume(total=n,hourly=n,checked=now) for url,n in [("small",2),("popular",20),("old",50)]}
    h=History({w.url:w.checked for w in works})
    h.active=rank_activity(works,volumes,now)
    assert h.active==["popular","small","old"]
    assert prioritize(["new","second","third"],[],h)==["new","popular","small"]
    h.stale=True
    assert prioritize(["new","second","third"],[],h)==["new","second","popular"]

def test_manual_budget():
    urls=[str(i) for i in range(15)]
    h=History()
    assert len(prioritize(urls,[],h))==3
    h.expanded_trial=True
    h.cooling={"0"}
    selected=prioritize(urls,["14"],h)
    assert len(set(selected))==10 and selected[0]=="14" and "0" not in selected
    assert prioritize(["1","1","2"],[],h)==["1","2"]

def test_comment_budget(monkeypatch):
    from backend.routers import collector
    from types import SimpleNamespace
    monkeypatch.setattr(collector,"search_results",lambda *_: SimpleNamespace(links=list(map(str,range(12)))))
    def read(uid,url,limit):
        assert limit==50
        return url,[dict(content=str(i)) for i in range(limit)]
    monkeypatch.setattr(collector,"auto_read",read)
    for manual,count in [(False,3),(True,10)]:
        history=History()
        history.expanded_trial=manual
        selected,rows,errors=collector.search_comments(1,"ktv",50,history)
        assert not errors and len(selected)==count and len(rows)==50*count
