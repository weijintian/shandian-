from test_tasks import collector,Mock
from types import SimpleNamespace
from fastapi import HTTPException
import pytest

def test_skip_only_changed_work(monkeypatch):
    links=["https://www.douyin.com/video/"+str(n) for n in range(3)]
    monkeypatch.setattr(collector,"search_results",Mock(return_value=SimpleNamespace(links=links)))
    monkeypatch.setattr(collector,"auto_read",Mock(side_effect=[(links[0],[dict(content="a")]),collector.WorkChanged(),(links[2],[dict(content="b")])]))
    selected,rows,errors=collector.search_comments(1,"test",6,{})
    assert len(selected)==3 and sum(errors.values())==1
    assert [x["source_video_url"] for x in rows]==links[::2]
    monkeypatch.setattr(collector,"auto_read",Mock(side_effect=HTTPException(428,"verification")))
    with pytest.raises(HTTPException):collector.search_comments(1,"test",6,{})
