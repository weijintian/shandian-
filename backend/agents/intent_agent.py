import re, unicodedata
import re, unicodedata
import re, unicodedata
from typing import Dict, Any, Optional, List
from backend.models import StoreProfile
from backend.agents.llm_client import chat_completion, safe_parse_json

HIGH_INTENT_KEYWORDS = [
    "多少钱", "价格", "收费", "怎么订", "预定", "预订", "订房", "有房吗", "还有房",
    "地址", "在哪", "哪里", "位置", "团购", "链接", "套餐", "怎么买",
    "发票", "开发票", "低消", "最低消费",
]
MID_INTENT_KEYWORDS = [
    "推荐", "好玩", "音响", "效果", "环境", "包厢", "大包", "中包", "小包",
    "生日", "布置", "团建", "聚会", "唱歌", "通宵", "深夜", "酒水", "果盘",
]
SPAM_KEYWORDS = ["互关", "互赞", "回关", "专业代运营", "私信领", "兼职"]


async def analyze_lead_intent(
    content: str,
    video_title: str = "",
    store: Optional[StoreProfile] = None,
) -> Dict[str, Any]:
    """
    AI 意图识别 Agent：判断社媒用户评论/私信的 KTV 消费意向。
    优先调用大模型，未配置 API Key 时使用精准规则引擎兜底。
    """
    direct=direct_intent(content)
    if direct:return direct
    direct=direct_intent(content)
    if direct:return direct
    direct=direct_intent(content)
    if direct:return direct
    city = store.city if store else "本地"
    system_prompt = (
        f"你是{city}一家热门派对KTV的资深获客分析专家。"
        "请分析用户在抖音/小红书/快手的评论，判断其到KTV消费的真实意向，严格输出JSON："
        '{"intent_level":"A或B或C","intent_score":0到100整数,'
        '"scene_tags":["标签1","标签2"],"extracted_needs":"提炼人数/时间/场景/预算等需求",'
        '"reason":"简短判断理由(30字内)"}'
        "\n分级标准：\n"
        "- A级(80-100)：明确询问价格、位置、订房、团购、今晚/周末有没有房、生日/团建报价。\n"
        "- B级(50-79)：求推荐KTV、询问音响/环境/包厢大小/低消/生日布置等咨询意向。\n"
        "- C级(0-49)：纯夸赞、@好友闲聊、吐槽、同行互关广告。"
    )
    user_prompt = f"来源视频标题：{video_title}\n用户评论：{content}"

    raw = await chat_completion(
        system_prompt, user_prompt, store=store, temperature=0.2, expect_json=True
    )
    parsed = safe_parse_json(raw)
    if parsed and parsed.get("intent_level") in ("A", "B", "C"):
        tags = parsed.get("scene_tags", [])
        if isinstance(tags, list):
            tags_str = ",".join(str(t) for t in tags[:4])
        else:
            tags_str = str(tags)
        return {
            "intent_level": parsed["intent_level"],
            "intent_score": int(parsed.get("intent_score", 60)),
            "scene_tags": tags_str,
            "extracted_needs": str(parsed.get("extracted_needs", ""))[:240],
            "ai_reason": str(parsed.get("reason", "大模型智能判定"))[:240],
        }

    return _rule_based_intent(content)


def direct_intent(content):
    text=re.sub(r"\s+","",unicodedata.normalize("NFKC",content))
    if any(k in text for k in SPAM_KEYWORDS) or re.search("代订加我|联系我订|找我订|招聘|招人|无需订房|不订房|不想去|不去了|不要订|别去|避雷|已经订好",text):
        return dict(intent_level="C",intent_score=8,scene_tags="非消费咨询",extracted_needs="",ai_reason="包含推广、拒绝或已完成预订的表达")
    rules=[
        ("询价",r"多少钱|价格|价位|报价|咋收费|怎么收费|低消|最低消费|多少米|人均多少|什么价|费用多少|怎么收费|多钱"),
        ("订房",r"订房|订包|预[定订约]|可以订|怎么[订定]|能[订定]|想[订定]|留个包"),
        ("查空房",r"有(?:没有)?(?:空|小|中|大)?(?:包厢|包间|房|包房|空位)|空房|还有包|满了吗"),
        ("问地址",r"地址|在哪|哪里|位置|怎么走|定位|导航到"),
    ]
    hits=[name for name,pattern in rules if re.search(pattern,text)]
    if not hits:return
    if re.search("太贵|价格高|价格贵|位置不错|位置好|价格便宜|价格实惠|有房产",text) and not re.search("吗|呢|[?]|多少|怎么|想订",text):return dict(intent_level="C",intent_score=25,scene_tags="评价",extracted_needs="",ai_reason="仅评价价格或位置")
    extras=re.findall(r"今晚|今夜|今天|现在|明晚|明天|周[末一二三四五六日]|\d{1,2}(?:人|位|点)",text)
    urgent=any(k in extras for k in ("今晚","今夜","今天","现在"))
    return dict(intent_level="A",intent_score=min(99,85+5*(len(hits)-1)+10*urgent),
        scene_tags=",".join(hits+extras[:3]),extracted_needs=" · ".join(extras[:3]+hits),
        ai_reason="明确咨询"+"、".join(hits)+("，当天需求优先跟进" if urgent else ""))

def direct_intent(content):
    text=re.sub(r"\s+","",unicodedata.normalize("NFKC",content))
    if any(k in text for k in SPAM_KEYWORDS) or re.search("代订加我|联系我订|找我订|招聘|招人|无需订房|不订房|不想去|不去了|不要订|别去|避雷|已经订好",text):
        return dict(intent_level="C",intent_score=8,scene_tags="非消费咨询",extracted_needs="",ai_reason="包含推广、拒绝或已完成预订的表达")
    rules=[
        ("询价",r"多少钱|价格|价位|报价|咋收费|怎么收费|低消|最低消费|多少米|人均多少|什么价|费用多少|怎么收费|多钱"),
        ("订房",r"订房|订包|预[定订约]|可以订|怎么[订定]|能[订定]|想[订定]|留个包"),
        ("查空房",r"有(?:没有)?(?:空|小|中|大)?(?:包厢|包间|房|包房|空位)|空房|还有包|满了吗"),
        ("问地址",r"地址|在哪|哪里|位置|怎么走|定位|导航到"),
    ]
    hits=[name for name,pattern in rules if re.search(pattern,text)]
    if not hits:return
    if re.search("太贵|价格高|价格贵|位置不错|位置好|价格便宜|价格实惠|有房产",text) and not re.search("吗|呢|[?]|多少|怎么|想订",text):return dict(intent_level="C",intent_score=25,scene_tags="评价",extracted_needs="",ai_reason="仅评价价格或位置")
    extras=re.findall(r"今晚|今夜|今天|现在|明晚|明天|周[末一二三四五六日]|\d{1,2}(?:人|位|点)",text)
    urgent=any(k in extras for k in ("今晚","今夜","今天","现在"))
    return dict(intent_level="A",intent_score=min(99,85+5*(len(hits)-1)+10*urgent),
        scene_tags=",".join(hits+extras[:3]),extracted_needs=" · ".join(extras[:3]+hits),
        ai_reason="明确咨询"+"、".join(hits)+("，当天需求优先跟进" if urgent else ""))

def direct_intent(content):
    text=re.sub(r"\s+","",unicodedata.normalize("NFKC",content))
    if any(k in text for k in SPAM_KEYWORDS) or re.search("代订加我|联系我订|找我订|招聘|招人|无需订房|不订房|不想去|不去了|不要订|别去|避雷|已经订好",text):
        return dict(intent_level="C",intent_score=8,scene_tags="非消费咨询",extracted_needs="",ai_reason="包含推广、拒绝或已完成预订的表达")
    rules=[
        ("询价",r"多少钱|价格|价位|报价|咋收费|怎么收费|低消|最低消费|多少米|人均多少|什么价|费用多少|怎么收费|多钱"),
        ("订房",r"订房|订包|预[定订约]|可以订|怎么[订定]|能[订定]|想[订定]|留个包"),
        ("查空房",r"有(?:没有)?(?:空|小|中|大)?(?:包厢|包间|房|包房|空位)|空房|还有包|满了吗"),
        ("问地址",r"地址|在哪|哪里|位置|怎么走|定位|导航到"),
    ]
    hits=[name for name,pattern in rules if re.search(pattern,text)]
    if not hits:return
    if re.search("太贵|价格高|价格贵|位置不错|位置好|价格便宜|价格实惠|有房产",text) and not re.search("吗|呢|[?]|多少|怎么|想订",text):return dict(intent_level="C",intent_score=25,scene_tags="评价",extracted_needs="",ai_reason="仅评价价格或位置")
    extras=re.findall(r"今晚|今夜|今天|现在|明晚|明天|周[末一二三四五六日]|\d{1,2}(?:人|位|点)",text)
    urgent=any(k in extras for k in ("今晚","今夜","今天","现在"))
    return dict(intent_level="A",intent_score=min(99,85+5*(len(hits)-1)+10*urgent),
        scene_tags=",".join(hits+extras[:3]),extracted_needs=" · ".join(extras[:3]+hits),
        ai_reason="明确咨询"+"、".join(hits)+("，当天需求优先跟进" if urgent else ""))

def _rule_based_intent(content: str) -> Dict[str, Any]:
    direct=direct_intent(content)
    if direct:return direct
    direct=direct_intent(content)
    if direct:return direct
    direct=direct_intent(content)
    if direct:return direct
    text = content.strip()
    if any(k in text for k in SPAM_KEYWORDS):
        return {
            "intent_level": "C",
            "intent_score": 10,
            "scene_tags": "同行/广告",
            "extracted_needs": "无效广告线索",
            "ai_reason": "检测到互关/营销类关键词，自动过滤",
        }

    high_hits = [k for k in HIGH_INTENT_KEYWORDS if k in text]
    mid_hits = [k for k in MID_INTENT_KEYWORDS if k in text]

    tags: List[str] = []
    if any(k in text for k in ["生日", "过生", "布置", "气球"]):
        tags.append("生日派对")
    if any(k in text for k in ["团建", "公司", "发票", "20人", "18人"]):
        tags.append("公司团建")
    if any(k in text for k in ["闺蜜", "朋友", "兄弟", "聚会"]):
        tags.append("朋友聚会")
    if any(k in text for k in ["多少钱", "价格", "收费", "团购", "套餐", "低消"]):
        tags.append("问价团购")
    if any(k in text for k in ["订房", "有房", "今晚", "地址", "在哪", "哪里"]):
        tags.append("急需订房")
    if any(k in text for k in ["推荐", "音响", "好玩"]):
        tags.append("求推荐咨询")

    if len(high_hits) >= 2 or (len(high_hits) >= 1 and len(mid_hits) >= 1):
        score = min(98, 82 + len(high_hits) * 4 + len(mid_hits) * 2)
        return {
            "intent_level": "A",
            "intent_score": score,
            "scene_tags": ",".join(tags[:4]) or "强意向订房",
            "extracted_needs": f"命中高意向词：{','.join(high_hits[:4])}",
            "ai_reason": "明确咨询价格/位置/订房需求，建议立即私信或评论截流",
        }
    elif len(high_hits) == 1 or len(mid_hits) >= 2:
        score = min(78, 58 + len(high_hits) * 8 + len(mid_hits) * 5)
        return {
            "intent_level": "B",
            "intent_score": score,
            "scene_tags": ",".join(tags[:4]) or "潜在聚会咨询",
            "extracted_needs": f"关注点：{','.join((high_hits + mid_hits)[:4])}",
            "ai_reason": "存在明显KTV聚会或体验咨询意向，适合种草引导私信",
        }
    else:
        return {
            "intent_level": "C",
            "intent_score": 25 if "@" in text else 18,
            "scene_tags": ",".join(tags[:2]) or "泛互动",
            "extracted_needs": "暂无明确消费需求",
            "ai_reason": "普通互动或泛闲聊评论，优先级较低",
        }
