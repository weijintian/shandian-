"""行业资料与本地意向识别词表，在未配置大模型时也可用。"""
import json
from typing import Optional

from backend.models import StoreProfile


# 行业内的明确消费动作，以及尚在了解服务的咨询。
INDUSTRY_TERMS = {
    "KTV": (("订房", "订包", "留房", "有房", "有包间", "有包厢", "还有包", "空房", "空包厢"),
            ("音响", "包厢", "大包", "中包", "小包", "生日", "布置", "团建", "聚会", "唱歌", "通宵")),
    "餐饮": (("订座", "订桌", "留座", "有位", "有桌", "空桌", "订餐", "排号", "订包间"),
            ("口味", "菜品", "菜单", "忌口", "包间", "排队", "停车", "聚餐", "招牌菜")),
    "摄影": (("约拍", "档期", "定金", "订金", "约个时间"), ("样片", "客片", "精修", "底片", "妆造", "写真")),
    "美业": (("约时间", "约个时间", "约老师", "约店长", "可约"), ("发型", "美甲", "护理", "颜色", "款式", "睫毛")),
    "健身": (("办卡", "买课", "约课", "预约体验"), ("团课", "私教", "教练", "次卡", "体验课", "器械")),
    "家政": (("上门时间", "能上门", "可以上门", "约保洁", "下单"), ("保洁", "深度清洁", "清洗", "阿姨", "服务范围")),
}


def guidance(store: Optional[StoreProfile]) -> dict:
    g = store.guidance if store else None
    return {
        "industry": (g.industry if g else None) or "KTV",
        "business_description": (g.business_description if g else None) or "",
        "intent_prompt": (g.intent_prompt if g else None) or "",
        "reply_style": (g.reply_style if g else None) or "",
    }


_FACT_FIELDS = {
    "store_name": "门店名称", "city": "城市", "district": "商圈", "address": "地址",
    "highlights": "卖点", "business_hours": "营业时间", "packages_json": "套餐",
}


def _filter_examples(store: Optional[StoreProfile]):
    """Exclude exact sample values, without changing the store or its historical data."""
    facts, examples = {}, []
    for field, label in _FACT_FIELDS.items():
        value = getattr(store, field, "") or ""
        demo = StoreProfile.__table__.c[field].default.arg
        if field == "packages_json":
            try:
                rows = json.loads(value or "[]")
            except ValueError:
                rows = []
            samples = json.loads(demo)
            keep = [r for r in rows if isinstance(r,dict) and r not in samples] if isinstance(rows,list) else []
            if keep != rows:
                examples.append(label)
            value = json.dumps(keep, ensure_ascii=False)
        elif value.strip() == demo and (field != "city" or "门店名称" in examples):
            value = ""
            examples.append(label)
        facts[field] = value
    return facts, examples


def sample_fields(store: StoreProfile) -> list:
    return _filter_examples(store)[1]


def store_facts(store: Optional[StoreProfile]) -> dict:
    return {**guidance(store), **_filter_examples(store)[0]}
