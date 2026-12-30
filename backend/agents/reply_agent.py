import json
from typing import List, Dict, Any, Optional
from backend.models import StoreProfile
from backend.agents.llm_client import chat_completion, safe_parse_json


def sanitize_forbidden_words(text: str, store: Optional[StoreProfile]) -> str:
    """防抖音风控过滤：替换评论区敏感引流词"""
    if not text:
        return text
    forbidden = (
        store.forbidden_words if store and store.forbidden_words else "微信,加V,VX,微信号,手机号,转账"
    )
    replacements = {
        "加微信": "看我主页联系",
        "微信号": "主页联系方式",
        "微信": "主页绿泡泡",
        "加V": "看主页",
        "VX": "主页",
        "手机号": "主页电话",
        "转账": "平台下单",
    }
    cleaned = text
    for bad, good in replacements.items():
        if bad in cleaned:
            cleaned = cleaned.replace(bad, good)
    for word in [w.strip() for w in forbidden.split(",") if w.strip()]:
        if word in cleaned and word not in replacements:
            cleaned = cleaned.replace(word, "相关渠道")
    return cleaned


def _format_store_context(store: Optional[StoreProfile]) -> str:
    if not store:
        return "门店：星耀派对KTV，主打全景巨幕、顶级音响、免费生日布置、超值团购套餐。"
    try:
        pkgs = json.loads(store.packages_json or "[]")
        pkg_text = "；".join(
            f"{p.get('name')}({p.get('price')}：{p.get('detail')})" for p in pkgs
        )
    except Exception:
        pkg_text = store.packages_json or ""
    return (
        f"门店名称：{store.store_name}\n"
        f"所在城市/商圈：{store.city} {store.district}\n"
        f"详细地址：{store.address}\n"
        f"营业时间：{store.business_hours}\n"
        f"核心卖点：{store.highlights}\n"
        f"主推套餐：{pkg_text}\n"
        f"订房电话：{store.phone}"
    )


async def generate_anti_ban_replies(
    comment: str,
    author_name: str = "朋友",
    scene_tags: str = "",
    store: Optional[StoreProfile] = None,
) -> List[Dict[str, str]]:
    """
    AI 话术生成 Agent：针对评论生成 3 种不同风格的自然、防风控回复。
    """
    store_ctx = _format_store_context(store)
    system_prompt = (
        "你是抖音本地生活KTV金牌运营，擅长在评论区自然种草并引导客户私信订房。"
        "必须严格遵守抖音社区规范：绝不出现“加微信/VX/手机号/转账”等硬广违规词，"
        "用“滴我/看我主页/私你一份优惠”等自然口语替代，每条回复控制在35~65字。\n"
        "严格输出JSON格式：\n"
        '{"replies":[{"style":"热情友好型","text":"..."},{"style":"干货优惠型","text":"..."},{"style":"轻松种草型","text":"..."}]}'
    )
    user_prompt = (
        f"【门店资料】\n{store_ctx}\n\n"
        f"【客户信息】昵称：{author_name}，场景标签：{scene_tags}\n"
        f"【客户原评论】{comment}\n"
        "请生成3条不同风格的回复："
    )

    raw = await chat_completion(
        system_prompt, user_prompt, store=store, temperature=0.75, expect_json=True
    )
    parsed = safe_parse_json(raw)
    if parsed and isinstance(parsed.get("replies"), list) and len(parsed["replies"]) > 0:
        results = []
        for item in parsed["replies"][:3]:
            results.append(
                {
                    "style": str(item.get("style", "推荐话术")),
                    "text": sanitize_forbidden_words(str(item.get("text", "")), store),
                }
            )
        return results

    # 规则兜底：结合门店真实资料生成3种自然话术
    district = store.district if store else "核心商圈"
    store_name = store.store_name if store else "我们店"
    if "生日" in comment or "生日" in scene_tags:
        fallback = [
            {
                "style": "热情友好型",
                "text": f"提前祝生日快乐呀！我们在{district}，生日派对房可以免费做气球灯牌布置，踢我一下发你包厢实拍和专属券~",
            },
            {
                "style": "干货优惠型",
                "text": f"{store_name}就在{district}，生日中包398含酒水+果盘+免费基础布置，点我头像私发你今日空房和优惠链接！",
            },
            {
                "style": "轻松种草型",
                "text": f"过生日选全景主题房超好出片！音响也是JBL的，几个人呀？私你一个内部体验价参考下~",
            },
        ]
    elif "团建" in comment or "公司" in comment:
        fallback = [
            {
                "style": "热情友好型",
                "text": f"公司团建太合适啦！我们有20人豪华派对大包带独立洗手间，可开正规发票，私你一份团建专属报价单~",
            },
            {
                "style": "干货优惠型",
                "text": f"{district}{store_name}大包套餐698唱5小时含酒水果盘，无隐形消费，点主页可以直接看空房或私我留房！",
            },
            {
                "style": "轻松种草型",
                "text": f"上周刚接了好几场公司团建，气氛拉满还能免费投屏玩游戏，大概多少人呀？私发你几款大包实拍图！",
            },
        ]
    else:
        fallback = [
            {
                "style": "热情友好型",
                "text": f"宝子我们在{district}，交通超方便！音响和氛围拉满，几个人过来玩呀？私你一份今天的特惠套餐~",
            },
            {
                "style": "干货优惠型",
                "text": f"{store_name}小包198起含果盘小吃酒水，绝无隐形消费，点我主页就能看团购，也可以直接私我帮你查今晚空房！",
            },
            {
                "style": "轻松种草型",
                "text": f"来{district}唱歌真的可以冲一下我们家，曲库新、包厢拍照超出片，私我给你留个内部福利券呀~",
            },
        ]
    return [
        {"style": r["style"], "text": sanitize_forbidden_words(r["text"], store)}
        for r in fallback
    ]


async def generate_dm_auto_reply(
    user_message: str,
    store: Optional[StoreProfile] = None,
) -> str:
    """
    抖音企业号私信智能客服 Agent：自动回答价格、地址、订房、套餐并引导留资到店。
    """
    store_ctx = _format_store_context(store)
    system_prompt = (
        "你是KTV官方抖音号金牌在线客服，负责热情、专业、简短地回复客户私信，"
        "目标是在2~3轮对话内问清【到店时间 + 人数 + 是否过生日/团建】并引导预订留资。"
        "每次回复控制在80字以内，语气亲切自然，不要机械。"
    )
    user_prompt = f"【门店资料】\n{store_ctx}\n\n【客户私信】{user_message}\n请回复："
    raw = await chat_completion(system_prompt, user_prompt, store=store, temperature=0.5)
    if raw:
        return raw.strip()

    # 本地兜底智能问答
    msg = user_message
    store_name = store.store_name if store else "星耀派对KTV"
    address = store.address if store else "市中心核心商圈"
    hours = store.business_hours if store else "13:00-次日06:00"
    phone = store.phone if store else "400-888-9999"

    if any(k in msg for k in ["在哪", "地址", "位置", "怎么走"]):
        return f"宝子您好！{store_name}在【{address}】，营业时间{hours}。您打算几点过来、大概几个人呀？我提前帮您看好合适包厢~"
    if any(k in msg for k in ["价格", "多少钱", "套餐", "收费", "团购"]):
        return f"您好！目前超值欢唱小包198元/4小时起（含果盘酒水），生日主题中包398元（送免费布置），团建大包698元。您这边大概几位、什么时候来？我给您发对应优惠券！"
    if any(k in msg for k in ["生日", "布置"]):
        return f"提前祝生日快乐🎂！我们中/大包提前预约都送免费气球+灯牌基础布置，还能放生日祝福视频！请问哪天、大概几个人呀？我帮您锁定网红房~"
    if any(k in msg for k in ["订房", "预约", "留房", "今晚", "电话"]):
        return f"没问题！您可以直接发我【贵姓 + 人数 + 到店时间】，或者拨打订房专线 {phone}，我马上为您锁房并赠送一份果盘福利🎁！"
    return f"欢迎咨询{store_name}🎤！我们位于{address}，JBL顶级音响+超值酒水套餐无隐形消费。请问您计划什么时候过来、大概几个人呀？我为您推荐最划算的包厢~"
