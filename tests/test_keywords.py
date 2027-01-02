from test_tasks import radar,workspace
from backend.agents.ktv_keywords import WORDS,JOBS,presets
from backend.agents.intent_agent import _rule_based_intent

def test_all_keywords():
    assert len(set(w for w,k in WORDS))==215
    terms="，".join(w for w,k in WORDS)
    for w,k in WORDS:
        assert w in radar.match_terms(w,terms)
        result=_rule_based_intent(w)
        if k in JOBS:assert result["scene_tags"].startswith("求职咨询"),w
        else:assert result["intent_level"] in ("A","B"),w
    assert _rule_based_intent("招聘联系方式，工资多少钱")["intent_level"]=="C"
    assert _rule_based_intent("包厢一天多少钱")["intent_level"]=="A"

def test_keyword_api(workspace):
    client,_=workspace
    assert client.get("/api/radar/ktv-keywords").json()==presets()
