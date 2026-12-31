"""Opt-in, isolated integration check. No production login, leads or scraped data."""
import getpass
import os
import secrets
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient


def check():
    key = os.environ.get("LLM_API_KEY") or getpass.getpass("API key: ")
    if not key or not os.environ.get('LLM_BASE_URL') or not os.environ.get('LLM_MODEL'):
        raise SystemExit("Set LLM_BASE_URL and LLM_MODEL and provide the matching API key")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(DATABASE_URL='sqlite:///'+tmp+'/live.db', APP_ENV='production',
                          ADMIN_USERNAME='synthetic', ADMIN_PASSWORD=secrets.token_urlsafe(18),
                          SECRET_KEY=secrets.token_urlsafe(32), DOUYIN_WEBHOOK_TOKEN=secrets.token_urlsafe(32),
                          LLM_API_KEY=key)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from backend.main import app
        with TestClient(app) as client:
            login=client.post('/api/auth/login',json=dict(username='synthetic',password=os.environ['ADMIN_PASSWORD']))
            login.raise_for_status()
            client.headers['Authorization']='Bearer '+login.json()['access_token']
            for industry, question, level in [
                ('KTV', '今晚八点我们八个人想订个中包，还有空房吗？多少钱？', 'A'),
                ('摄影', '我们俩周六想拍情侣照，能预约吗？请问套餐报价多少？', 'A'),
                ('摄影', '互赞互关，代运营找我。', 'C'),
            ]:
                result=client.put('/api/store',json=dict(industry=industry,city='示例市',store_name='演示门店',
                   business_description='提供'+industry+'预约服务',address='',phone='',packages_json='[]',
                   district='',highlights='',reply_style='用一句自然的中文回复，不虚构价格和空档。'))
                result.raise_for_status()
                result=client.post('/api/store/test-ai',json={'content':question})
                if result.status_code!=200:
                    raise RuntimeError((result.status_code,result.json().get('detail')))
                data=result.json()
                a=data['analysis']
                print(industry,data['model'],a['intent_level'],a['intent_score'],data['latency_ms'],
                      'ms',len(data['replies']),data['replies'][0]['text'][:100],flush=True)
                assert data['ok'] and data['model']==os.environ['LLM_MODEL'] and a['intent_level']==level
                assert data['replies'] and all(r['text'] for r in data['replies'])
                if industry!='KTV':
                    assert not any('KTV' in r['text'].upper() or '包厢' in r['text'] for r in data['replies'])
                assert key not in result.text and key not in client.get('/api/store').text
            assert client.get('/api/leads').json()==[]
            print('Strict integration passed. No leads created by the preview.')
            # Exercise the actual ingestion path separately, only in this temporary DB.
            batch = {"items":[dict(author_name="演示用户",content="周六拍情侣写真能约吗？多少钱？",
                                   source_video_url="https://www.xiaohongshu.com/explore/65ab1234567890abcdef1234")]}
            imported = client.post("/api/xiaohongshu/import",json=batch)
            imported.raise_for_status()
            assert imported.json()["high_intent"] == 1
            assert client.post("/api/xiaohongshu/import",json=batch).json()["duplicates"] == 1
            lead, = client.get("/api/leads").json()
            assert lead["intent_level"]=="A" and not lead["ai_reason"].startswith("本地规则")
            assert lead["suggested_replies"] and all(not r["style"].startswith("本地模板") for r in lead["suggested_replies"])
            print("Real model → CRM → deduplication passed (temporary database).")


if __name__=='__main__':
    check()
