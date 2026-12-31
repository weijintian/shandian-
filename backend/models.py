from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Text, Boolean, DateTime, ForeignKey, Float
)
from sqlalchemy.orm import relationship
from backend.database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, index=True, nullable=False)
    display_name = Column(String(64), nullable=False)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(32), default="staff")  # admin | staff
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class StoreProfile(Base):
    __tablename__ = "store_profiles"

    id = Column(Integer, primary_key=True, index=True)
    store_name = Column(String(128), default="星耀派对KTV（旗舰店）")
    city = Column(String(64), default="成都")
    district = Column(String(64), default="春熙路/太古里商圈")
    address = Column(String(256), default="春熙路步行街核心商圈88号3楼（地铁2号线直达）")
    phone = Column(String(64), default="400-888-9999")
    wechat_id = Column(String(64), default="KTV_VIP_888")
    business_hours = Column(String(128), default="13:00 - 次日 06:00")
    packages_json = Column(
        Text,
        default='[{"name":"闺蜜/兄弟欢唱小包","price":"198元/4小时","detail":"含果盘+小吃2份+软饮6瓶"},{"name":"网红生日派对中包","price":"398元/4小时","detail":"免费基础生日布置+百威12支+大果盘"},{"name":"公司团建豪华派对大包","price":"698元/5小时","detail":"可容纳20人+独立洗手间+啤酒24支+果盘2份"}]',
    )
    highlights = Column(
        Text,
        default="JBL顶级音响、全景巨幕激光灯效、免费生日气球灯牌布置、无隐形消费、深夜场超值团购",
    )
    forbidden_words = Column(
        Text,
        default="微信,加V,VX,微信号,手机号,转账,最低价,第一",
    )
    auto_reply_enabled = Column(Boolean, default=True)

    # 运行时可配置的大模型与平台凭据（优先于 .env）
    llm_api_key = Column(String(256), default="")
    llm_base_url = Column(String(256), default="https://api.deepseek.com/v1")
    llm_model = Column(String(128), default="deepseek-chat")
    kling_api_key = Column(String(256), default="")
    douyin_collector_url = Column(String(256), default="")
    douyin_collector_token = Column(String(256), default="")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    guidance = relationship("StoreGuidance", uselist=False, lazy="joined",
                            cascade="all, delete-orphan")


class StoreGuidance(Base):
    """单独建表，已有门店无需重建表或重写历史数据。"""
    __tablename__ = "store_guidance"

    store_id = Column(Integer, ForeignKey("store_profiles.id"), primary_key=True)
    industry = Column(String(64), nullable=False, default="KTV")
    business_description = Column(Text, nullable=False, default="")
    intent_prompt = Column(Text, nullable=False, default="")
    reply_style = Column(Text, nullable=False, default="")


class MonitorTask(Base):
    __tablename__ = "monitor_tasks"

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String(32), default="douyin", index=True)  # douyin | xiaohongshu | kuaishou
    task_type = Column(String(32), default="keyword")  # keyword | account | video
    target_value = Column(String(256), nullable=False)
    city_filter = Column(String(64), default="")
    is_active = Column(Boolean, default=True)
    total_leads = Column(Integer, default=0)
    last_run_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Lead(Base):
    __tablename__ = "leads"

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String(32), default="douyin", index=True)
    source_type = Column(String(32), default="comment")  # comment | dm | import
    source_video_title = Column(String(256), default="")
    source_video_url = Column(String(512), default="")
    author_name = Column(String(128), nullable=False)
    author_id = Column(String(128), default="", index=True)
    content = Column(Text, nullable=False)

    # AI 意图识别结果
    intent_level = Column(String(8), default="C", index=True)  # A | B | C
    intent_score = Column(Integer, default=0)
    scene_tags = Column(String(256), default="")  # 逗号分隔，如：生日派对,问价订房
    extracted_needs = Column(String(256), default="")
    ai_reason = Column(Text, default="")

    # AI 话术建议
    suggested_replies_json = Column(Text, default="[]")
    selected_reply = Column(Text, default="")

    # CRM 转化漏斗
    status = Column(String(32), default="pending", index=True)  # pending | contacted | wechat_added | visited | invalid
    assigned_to_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    follow_up_notes = Column(Text, default="")

    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    assignee = relationship("User", foreign_keys=[assigned_to_id])


class DMMessage(Base):
    __tablename__ = "dm_messages"

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String(32), default="douyin")
    user_id = Column(String(128), index=True)
    user_name = Column(String(128), default="抖音用户")
    direction = Column(String(16), default="inbound")  # inbound | outbound
    content = Column(Text, nullable=False)
    is_ai_reply = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class MediaAsset(Base):
    __tablename__ = "media_assets"

    id = Column(Integer, primary_key=True, index=True)
    filename = Column(String(256), nullable=False)
    stored_name = Column(String(256), nullable=False)
    file_url = Column(String(512), nullable=False)
    media_type = Column(String(32), default="video")  # video | image | audio
    tags = Column(String(256), default="包厢实拍")
    file_size = Column(Integer, default=0)
    uploaded_by = Column(String(64), default="admin")
    created_at = Column(DateTime, default=datetime.utcnow)


class VideoTask(Base):
    __tablename__ = "video_tasks"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(256), nullable=False)
    mode = Column(String(32), default="script")  # script | remix | ai_gen
    scene = Column(String(64), default="生日派对")
    target_platform = Column(String(32), default="douyin")
    script_text = Column(Text, default="")
    storyboard_json = Column(Text, default="[]")
    captions_tags = Column(String(512), default="")
    ai_prompt = Column(Text, default="")
    source_asset_ids_json = Column(Text, default="[]")
    status = Column(String(32), default="draft")  # draft | queued | processing | completed | failed
    output_url = Column(String(512), default="")
    error_msg = Column(Text, default="")
    created_by = Column(String(64), default="admin")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class SocialAccount(Base):
    """抖音/小红书/快手 矩阵账号与防风控配额管理"""
    __tablename__ = "social_accounts"

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String(32), default="douyin", index=True)
    account_name = Column(String(128), nullable=False)
    account_type = Column(String(32), default="enterprise")  # enterprise(蓝V企业号) | personal(员工矩阵号)
    city_poi = Column(String(128), default="")
    daily_reply_limit = Column(Integer, default=40)
    today_reply_used = Column(Integer, default=0)
    status = Column(String(32), default="online")  # online | cooling(防风控冷却) | offline
    notes = Column(String(256), default="")
    created_at = Column(DateTime, default=datetime.utcnow)

