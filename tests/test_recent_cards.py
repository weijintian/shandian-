from datetime import datetime
from backend.search_results import rank_visible

def test_recent_cards():
    urls=['https://www.douyin.com/video/'+str(i) for i in range(6)]
    labels=['2026-12-12','昨天','1小时前','刚刚','12-31']
    ordered,recent,n=rank_visible(urls,zip(urls,labels),datetime(2027,1,2,6))
    assert n==5
    assert list(recent)==[urls[i] for i in (3,2,1,4)]
    assert ordered[-2:]==(urls[5],urls[0])
