"""AI 联调回归测试，内存数据库与模拟模型服务，无需真实 API 密钥。"""
import asyncio
import json
import os

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

for name in ("SECRET_KEY", "ADMIN_PASSWORD", "DOUYIN_WEBHOOK_TOKEN"):
    os.environ.setdefault(name, "test-ai-only")

from backend.agents.intent_agent import analyze_lead_intent
from backend.agents.reply_agent import generate_dm_auto_reply, generate_anti_ban_replies
from backend.agents.video_agent import generate_ktv_video_script
from backend.auth import get_current_user
from backend.config import settings
from backend.database import Base, get_db
from backend.models import Lead, StoreProfile, StoreGuidance, User, DMMessage
from backend.routers.store_router import router


@pytest.fixture
def workspace(monkeypatch):
    for key in ("LLM_API_KEY", "KLING_API_KEY", "DOUYIN_COLLECTOR_TOKEN"):
        monkeypatch.setattr(settings, key, "")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "https://model.example/v1")
    monkeypatch.setattr(settings, "LLM_MODEL", "example-model")

    async def offline(self, request, *args, **kwargs):
        pytest.fail("unexpected network request")
    monkeypatch.setattr(httpx.AsyncClient, "send", offline)

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    # 模拟已有门店升级：旧表和记录先于 guidance 表存在。
    StoreProfile.__table__.create(engine)
    with engine.begin() as conn:
        conn.execute(StoreProfile.__table__.insert().values(id=1, city="天津"))
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(router)
    user = User(id=1, role="admin")
    with Session(engine) as db, TestClient(app) as client:
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: user
        yield db, client, user
    engine.dispose()


def model_responses(monkeypatch, *responses):
    queue = iter(responses)
    requests = []

    async def respond(self, request, *args, **kwargs):
        requests.append(request)
        item = next(queue)
        if item == "timeout":
            raise httpx.ReadTimeout("gateway debug data")
        if isinstance(item, int):
            return httpx.Response(item, text="gateway debug data", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(item, ensure_ascii=False)}}]},
                              request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    return requests


def test_update_preserves_profile_and_secrets(workspace):
    db, client, user = workspace
    initial = client.get("/api/store").json()
    assert initial["industry"] == "KTV" and initial["city"] == "天津"
    assert db.query(StoreGuidance).count() == 0
    new = dict(industry="餐饮", business_description="本地菜", intent_prompt="优先订桌", reply_style="礼貌")
    secrets = dict(llm_api_key="model-secret", kling_api_key="video-secret", douyin_collector_token="collector-secret")
    assert client.put("/api/store", json={**new, **secrets}).status_code == 200
    assert client.put("/api/store", json={key: "  " for key in secrets}).status_code == 200
    data = client.get("/api/store").json()
    assert all(data[key] == value for key, value in new.items())
    assert data["llm_configured"] and data["kling_configured"] and data["collector_token_configured"]
    assert all(not data[key] for key in secrets)
    store = db.get(StoreProfile, 1)
    assert all(getattr(store, key) == value for key, value in secrets.items())
    assert initial["packages_json"] == store.packages_json
    assert client.put("/api/store", json={"llm_base_url": "https://other.example"}).status_code == 422
    user.role = "staff"
    staff = client.get("/api/store").json()
    assert all(not staff[key] for key in secrets)
    assert not staff["llm_base_url"]
    assert client.put("/api/store", json={"city": "上海"}).status_code == 403
    assert client.post("/api/store/test-ai", json={"content": "测试"}).status_code == 403


@pytest.mark.parametrize("data", [
    {"packages_json": "{"}, {"packages_json": "{}"}, {"packages_json": "[null]"},
    {"industry": "  "}, {"llm_base_url": "http://external.example"},
    {"llm_base_url": "https://api.example?key=invalid"},
])
def test_invalid_settings(workspace, data):
    _, client, _ = workspace
    assert client.put("/api/store", json=data).status_code == 422


ANALYSIS = {"intent_level": "A", "intent_score": 88, "scene_tags": ["询价"],
            "extracted_needs": "报价", "reason": "咨询套餐价格"}
SAMPLE = {"content": "请问多少钱？"}


def test_live_path_requires_two_real_responses_and_no_business_writes(workspace, monkeypatch):
    db, client, _ = workspace
    assert client.post("/api/store/test-ai", json=SAMPLE).status_code == 422
    assert client.put("/api/store", json=dict(industry="摄影", business_description="肖像照",
                                             intent_prompt="优先跟进档期", reply_style="简洁",
                                             llm_base_url="https://saved.example/v1")).status_code == 200
    monkeypatch.setattr(settings, "LLM_API_KEY", "env-model-key")
    requests = model_responses(monkeypatch, ANALYSIS, {"replies": [{"style": "简洁", "text": "请问计划哪天拍摄？"}]})
    result = client.post("/api/store/test-ai", json=SAMPLE)
    assert result.status_code == 200
    data = result.json()
    assert data["ok"] and data["model"] == settings.LLM_MODEL and data["analysis"]["intent_score"] == 88
    assert data["replies"][0]["text"] == "请问计划哪天拍摄？"
    assert len(requests) == 2
    for request in requests:
        assert str(request.url) == "https://model.example/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer env-model-key"
        payload = json.loads(request.content)
        assert payload["model"] == settings.LLM_MODEL
        assert "摄影" in str(payload) and "KTV" not in str(payload) and "包厢" not in str(payload)
    assert "优先跟进档期" in requests[0].content.decode()
    assert "简洁" in requests[1].content.decode()
    assert db.query(Lead).count() == db.query(DMMessage).count() == 0


@pytest.mark.parametrize(("responses", "expected"), [
    ((403,), 502), (("timeout",), 504), ((["invalid"],), 502),
    ((dict(ANALYSIS, intent_score="NaN"),), 502),
    ((dict(ANALYSIS, intent_score=30),), 502),
    ((ANALYSIS, {"replies": [None, {"text": ""}]}), 502),
    ((ANALYSIS, 429), 502),
])
def test_model_test_never_falls_back(workspace, monkeypatch, responses, expected):
    _, client, _ = workspace
    monkeypatch.setattr(settings, "LLM_API_KEY", "env-only")
    model_responses(monkeypatch, *responses)
    result = client.post("/api/store/test-ai", json=SAMPLE)
    assert result.status_code == expected
    assert "gateway debug data" not in result.text and "env-only" not in result.text


def test_non_ktv_fallback_and_existing_ktv_rules(workspace):
    db, client, _ = workspace
    assert asyncio.run(analyze_lead_intent("今晚八个人有包厢吗"))["intent_level"] == "A"
    assert asyncio.run(analyze_lead_intent("明天能做生日布置吗"))["intent_level"] == "B"
    assert asyncio.run(analyze_lead_intent("互关互赞"))["intent_level"] == "C"
    assert client.put("/api/store", json={"industry": "摄影"}).status_code == 200
    profile = db.get(StoreProfile, 1)
    assert asyncio.run(analyze_lead_intent("想约拍", store=profile))["intent_level"] == "A"
    assert asyncio.run(analyze_lead_intent("发几张样片吧", store=profile))["intent_level"] == "B"
    replies = asyncio.run(generate_anti_ban_replies("请问价格", store=profile))
    dm = asyncio.run(generate_dm_auto_reply("请问价格", store=profile))
    script = asyncio.run(generate_ktv_video_script("婚纱照", store=profile))
    assert "档期" in dm and "摄影" in str(script)
    assert all(w not in str([replies, dm, script]) for w in ("KTV", "包厢", "198元"))
    packages = '[{"name":"双人写真","price":"360元"}]'
    assert client.put("/api/store", json={"packages_json": packages}).status_code == 200
    assert "双人写真 360元" in asyncio.run(generate_dm_auto_reply("请问价格", store=profile))


def test_example_prices_and_address_not_sent_or_used_in_replies(workspace, monkeypatch):
    db,client,_ = workspace
    fields = client.get("/api/store").json()["sample_fields"]
    assert "地址" in fields and "套餐" in fields and "城市" not in fields
    store = db.get(StoreProfile, 1)
    original = store.packages_json
    local = asyncio.run(generate_dm_auto_reply("地址和价格是多少",store))
    assert "198" not in local and "春熙路" not in local
    monkeypatch.setattr(settings,"LLM_API_KEY","test-model")
    calls = model_responses(monkeypatch, ANALYSIS, {"replies":[{"text":"待核实"}]})
    assert client.post("/api/store/test-ai",json=SAMPLE).status_code==200
    assert all(token not in calls[1].content.decode() for token in ("春熙路", "198元", "398元", "698元","星耀派对","13:00"))
    assert store.packages_json == original


def test_edited_packages_retained_alongside_examples(workspace):
    db,client,_ = workspace
    store=db.get(StoreProfile,1)
    rows=json.loads(store.packages_json)+[dict(name="门店体验",price="75元")]
    assert client.put("/api/store",json=dict(packages_json=json.dumps(rows),address="门店自填地址")).status_code==200
    assert "地址" not in client.get("/api/store").json()["sample_fields"]
    text=asyncio.run(generate_dm_auto_reply("价格多少",store))
    assert "75元" in text and "398元" not in text
