import asyncio
import re
from collections import Counter
from sqlalchemy import Column, Integer, DateTime, String
from backend.database import Base, SessionLocal
from backend.public_comments import video_url, read_public_comments
import csv
import io
import json
from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session
from sqlalchemy import func

from backend.operations import WorkVolume,rank_activity,WorkActivity,ScanDuration,Acquisition,keyword_stats,ScanMetric,WatchPolicy,Follow,History,visible,rotation,send_notice,webhook
from fastapi import Request
from backend.config import settings
from backend.database import get_db
from backend.models import MonitorTask, Lead, DMMessage, VideoTask, User, SocialAccount
from backend.auth import get_current_user, require_admin
from backend.browser_status import block_reason
from backend.task_config import effective_city, find_task, keyword, search_query, task_city
from backend.routers.store_router import get_or_create_store
from backend.adapters.douyin import get_adapter
from backend.agents.intent_agent import analyze_lead_intent
from backend.agents.reply_agent import generate_anti_ban_replies, generate_dm_auto_reply
from backend.agents.llm_client import ModelError, resolve_llm_config

router = APIRouter(prefix="/api", tags=["线索雷达、CRM与私信客服"])


class FreshWindow(Base):
    __tablename__="collector_fresh_window"
    task_id=Column(Integer,primary_key=True)
    minutes=Column(Integer,nullable=False)


class SchedulePolicy(Base):
    __tablename__="collector_schedule_policy"
    task_id=Column(Integer,primary_key=True)
    minutes=Column(Integer,nullable=False)


class ScanLog(Base):
    __tablename__="collector_scan_log"
    id=Column(Integer,primary_key=True)
    task_id=Column(Integer,index=True)
    ended=Column(DateTime,index=True)
    outcome=Column(String(16))
    message=Column(String(256))


from sqlalchemy import event, case, select, or_

STAGES={"pending","contacted","replied","booked","won","wechat_added","visited","invalid"}
GUESTS=("", "dy_guest","guest","unknown","0","anonymous","null","None")

class Alert(Base):
    __tablename__="sales_alerts"
    __table_args__={"sqlite_autoincrement":True}
    id=Column(Integer,primary_key=True)
    kind=Column(String(16))
    ref=Column(Integer,index=True)
    created=Column(DateTime,default=datetime.utcnow,index=True)

class SalesNote(Base):
    __tablename__="sales_note_history"
    id=Column(Integer,primary_key=True)
    lead_id=Column(Integer,index=True)
    actor=Column(String(128))
    body=Column(String,nullable=False)
    created=Column(DateTime,default=datetime.utcnow)


class StageChange(Base):
    __tablename__="lead_changes"
    id=Column(Integer,primary_key=True)
    lead_id=Column(Integer,index=True)
    actor=Column(String(128))
    stage=Column(String(32))
    created=Column(DateTime,default=datetime.utcnow)

def related(db,lead):
    q=db.query(Lead)
    if not lead.author_id or lead.author_id in GUESTS:
        return q.filter(Lead.id==lead.id)
    return q.filter_by(platform=lead.platform,author_id=lead.author_id)

def one_per_customer(query,latest=False):
    anon=case((or_(Lead.author_id.is_(None),Lead.author_id.in_(GUESTS)),Lead.id),else_=0)
    rank=func.row_number().over(partition_by=(Lead.platform,Lead.author_id,anon),
        order_by=((CommentStamp.published.desc(),Lead.intent_score.desc(),Lead.id.desc()) if latest else (Lead.intent_score.desc(),Lead.id.desc()))).label("pos")
    rows=query.order_by(None).with_entities(Lead.id,rank).subquery()
    return query.filter(Lead.id.in_(select(rows.c.id).where(rows.c.pos==1)))

@event.listens_for(Lead,"before_insert")
def inherit_status(mapper,connection,lead):
    if lead.platform is None:lead.platform="douyin"
    if not lead.author_id or lead.author_id in GUESTS: return
    old=connection.execute(select(Lead.status,Lead.assigned_to_id,Lead.follow_up_notes).where(
        Lead.platform==lead.platform,Lead.author_id==lead.author_id).order_by(
        (Lead.status!="pending").desc(),Lead.updated_at.desc()).limit(1)).first()
    if old:
        lead.status,lead.assigned_to_id,lead.follow_up_notes=old

@event.listens_for(Lead,"after_insert")
def notify_sales(mapper,connection,lead):
    if lead.intent_level!="A" or lead.status in ("invalid","won"): return
    # Inserts run before the CommentStamp row exists. Never substitute ingestion time.
    published=getattr(lead,"_published",None)
    now=datetime.utcnow()
    if not published or not now-timedelta(hours=1)<=published<=now:return
    if lead.author_id and lead.author_id not in GUESTS:
        recent=connection.execute(select(Alert.id).join(Lead,Lead.id==Alert.ref).where(
            Alert.kind=="lead",Lead.platform==lead.platform,Lead.author_id==lead.author_id,
            Alert.created>=datetime.utcnow()-timedelta(minutes=15)).limit(1)).first()
        if recent:return
    connection.execute(Alert.__table__.insert().values(kind="lead",ref=lead.id))

@router.get("/sales/alerts")
def sales_alerts(user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    now=datetime.utcnow()
    recent_ids=select(CommentStamp.lead_id).where(CommentStamp.published.between(now-timedelta(hours=1),now))
    rows=db.query(Alert).filter(Alert.created>=now-timedelta(days=7),
        or_(~Alert.kind.in_(("lead","claim")),Alert.ref.in_(recent_ids)),
        or_(~Alert.kind.in_(("lead","claim","follow")),Alert.ref.in_(
            select(Lead.id).where(visible(user),or_(
                (Alert.kind=="follow") & ~Lead.status.in_(("invalid","won")),
                (Alert.kind!="follow") & (Lead.status=="pending") &
                ((Alert.kind!="claim") | Lead.assigned_to_id.is_(None))))))).order_by(Alert.id.desc()).limit(50).all()
    leads={l.id:l for l in db.query(Lead).filter(visible(user),Lead.id.in_([a.ref for a in rows if a.kind in ("lead","follow","claim")]))}
    stamps={s.lead_id:s.published for s in db.query(CommentStamp).filter(CommentStamp.lead_id.in_(leads))}
    tasks={t.id:t.target_value for t in db.query(MonitorTask).filter(MonitorTask.id.in_([a.ref for a in rows if a.kind!="lead"]))}
    holds={w.task_id:w.result for w in db.query(VideoWatch).filter(
        VideoWatch.next_run==datetime.max, VideoWatch.task_id.in_(tasks))}
    result=[]
    for a in rows:
        if a.kind in ("follow","claim"):
            l=leads.get(a.ref)
            if not l or l.status in ("invalid","won"):continue
            if a.kind=="claim" and (l.assigned_to_id or l.status!="pending" or a.created<now-timedelta(minutes=55)):continue
            title=("到期跟进" if a.kind=="follow" else "待认领")+" · "+l.author_name
            detail="请查看客户记录，确认后跟进"
        elif a.kind=="lead":
            l=leads.get(a.ref)
            if not l or l.status in ("invalid","won"):continue
            stamp=stamps.get(a.ref)
            if not stamp or not a.created-timedelta(hours=1)<=stamp<=a.created:continue
            minutes=int((now-stamp).total_seconds()//60)
            label="紧急" if minutes<5 else "优先" if minutes<15 else "高意向"
            title=label+" · "+l.author_name
            detail="评论于 "+(stamp+timedelta(hours=8)).strftime("%m-%d %H:%M")+" · "+l.content[:100]
        else:
            if a.ref not in tasks:continue
            title={"hold":"采集已暂停","stale":"连续三轮无近一小时评论"}.get(a.kind,"采集失败")
            detail=str(tasks[a.ref])[:64]+" · "+(holds.get(a.ref,"请检查任务状态") if a.kind=="hold" else "请检查运行记录")
        result.append(dict(id=a.id,kind=a.kind,ref=a.ref,title=title,detail=detail,time=a.created.isoformat()+"Z"))
    return result

@router.get("/sales/customer/{lead_id}")
def customer(lead_id:int,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    lead=db.query(Lead).filter(Lead.id==lead_id,visible(user)).first()
    if not lead:raise HTTPException(404,"客户不存在")
    group=related(db,lead).filter(visible(user))
    history=db.query(StageChange).filter(StageChange.lead_id.in_(group.with_entities(Lead.id).statement)).order_by(StageChange.id.desc()).limit(20)
    follow=db.query(Follow).filter(Follow.lead_id.in_(group.with_entities(Lead.id).statement)).first()
    notes=db.query(SalesNote).filter(SalesNote.lead_id.in_(group.with_entities(Lead.id).statement)).order_by(SalesNote.id.desc()).limit(20)
    return dict(notes=[dict(actor=n.actor,body=n.body,time=n.created.isoformat()+"Z") for n in notes],due=follow.due.isoformat()+"Z" if follow and follow.due else None,
        cents=follow.cents if follow else None,count=group.count(),changes=[dict(stage=x.stage,actor=x.actor,time=x.created.isoformat()+"Z") for x in history],
        comments=[dict(content=l.content[:500],url=l.source_video_url,time=l.created_at.isoformat()+"Z") for l in group.order_by(Lead.id.desc()).limit(20)])


def record_scan(db,tid,outcome,message):
    if outcome=="ok":
        db.query(Alert).filter(Alert.ref==tid,Alert.kind.in_(("hold","error"))).delete(synchronize_session=False)
    if outcome in ("hold","error"):
        last=db.query(ScanLog).filter_by(task_id=tid).order_by(ScanLog.id.desc()).first()
        if not last or last.outcome!=outcome or not db.query(Alert.id).filter(Alert.kind==outcome,Alert.ref==tid,Alert.created>=datetime.utcnow()-timedelta(minutes=30)).first():
            db.add(Alert(kind=outcome,ref=tid))
    db.add(ScanLog(task_id=tid,ended=datetime.utcnow(),outcome=outcome,message=message[:255]))


@router.get("/radar/history")
def history(_:User=Depends(get_current_user),db:Session=Depends(get_db)):
    return [dict(task_id=r.task_id,ended=r.ended.isoformat()+"Z",outcome=r.outcome,message=r.message)
            for r in db.query(ScanLog).order_by(ScanLog.id.desc()).limit(20)]


@router.post("/radar/tasks/{task_id}/interval")
async def interval_setting(task_id:int,minutes:int,recent_minutes:int=None,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    check_owner(db,task_id,user)
    if not db.get(AutoSource,task_id) or minutes not in (5,10,15,30,60):
        raise HTTPException(422,"请选择有效的自动任务和检测间隔")
    previous=db.get(FreshWindow,task_id)
    if recent_minutes is None and previous and 0<previous.minutes<minutes:
        raise HTTPException(422,"请同时扩大评论时间范围，避免漏掉两轮之间的评论")
    if recent_minutes is not None:
        if recent_minutes not in (0,5,15,30,60,180,1440) or 0<recent_minutes<minutes:
            raise HTTPException(422,"评论时间范围不能短于检查间隔")
        db.merge(FreshWindow(task_id=task_id,minutes=recent_minutes))
    db.merge(SchedulePolicy(task_id=task_id,minutes=minutes))
    row=db.get(VideoWatch,task_id)
    if row and row.next_run!=datetime.max and row.result!="扫描中":
        row.next_run=min(row.next_run,datetime.utcnow()+timedelta(minutes=minutes))
    db.commit()
    if _scheduler_wakeup is not None:_scheduler_wakeup.set()
    return {"minutes":minutes}


class VideoWatch(Base):
    __tablename__ = "video_watches"
    task_id = Column(Integer, primary_key=True)
    next_run = Column(DateTime, nullable=False)
    result = Column(String(256), default="等待首次扫描")


from backend.comment_time import comment_time


class CommentStamp(Base):
    __tablename__="lead_comment_stamps"
    lead_id=Column(Integer,primary_key=True)
    published=Column(DateTime,nullable=False,index=True)


def save_timed_lead(db,lead,published):
    lead._published=published
    db.add(lead)
    db.flush()
    if published:
        db.add(CommentStamp(lead_id=lead.id,published=published))


def scan_interval(db,task_id):
    policy=db.get(SchedulePolicy,task_id)
    if policy:return timedelta(minutes=policy.minutes)
    task=db.get(MonitorTask,task_id)
    return timedelta(minutes=5 if task and task.task_type=="keyword" else 15)


class RecentBatch(Base):
    __tablename__="recent_comment_batch"
    task_id=Column(Integer,primary_key=True)
    captured=Column(DateTime,nullable=False)
    payload=Column(String,nullable=False)


@router.get("/radar/tasks/{task_id}/comments")
def latest_comments(task_id:int,user:User=Depends(require_admin),db:Session=Depends(get_db)):
    batch=db.get(RecentBatch,task_id)
    if not batch or batch.captured<datetime.utcnow()-timedelta(hours=24):
        return {"items":[]}
    return {"captured":batch.captured.isoformat()+"Z","items":json.loads(batch.payload)}


class CommentRule(Base):
    __tablename__="radar_comment_rules"
    task_id=Column(Integer,primary_key=True)
    terms=Column(String(4096),default="")


@router.get("/radar/ktv-keywords")
def ktv_keywords(_:User=Depends(require_admin)):
    from backend.agents.ktv_keywords import presets
    return presets()


def match_terms(content,terms):
    import unicodedata,re
    def norm(text):
        return "".join(unicodedata.normalize("NFKC",text).casefold().split())
    text=norm(content)
    compact=re.sub(r"[\W_]+","",text)
    variants = {
        "订房":("大包","小包","中包","能坐","坐得下","坐下","容纳","有房","有包厢","有包间","有没有包","还有包","空房","预订","订包","能订","定房","定包","留房","空包厢","空包间","想订","想定"),
        "怎么联系":("联系电话","联系方式","电话多少","怎么加你","咋联系","有微信吗","怎么咨询"),
        "价格":("多少钱","多少米","多钱","价位","怎么收费","咋收费","什么价","报价","低消","最低消费","费用多少","人均多少"),
        "地址":("怎么走","在哪里","在哪儿","在哪","哪里","位置","定位","导航到"),
    }
    words=[w.strip() for w in re.split(r"[,，、;；\n]+",terms) if w.strip()]
    candidates=words+[v for w in words for v in variants.get(norm(w),())]
    return list(dict.fromkeys(w for w in candidates if norm(w) in text or (norm(w).isalnum() and norm(w) in compact)))



class SearchWork(Base):
    __tablename__="radar_search_works"
    task_id=Column(Integer,primary_key=True)
    url=Column(String(512),primary_key=True)
    checked=Column(DateTime,nullable=False)


class AutoSource(Base):
    __tablename__="video_auto_sources"
    task_id=Column(Integer,primary_key=True)
    mode=Column(String(16),nullable=False)
    owner_id=Column(Integer,nullable=False)
    resolved=Column(String(512),default="")


class TaskTransfer(Base):
    """Persist ownership changes independently from the seven-day scan log."""
    __tablename__ = "collector_task_transfers"
    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, index=True, nullable=False)
    task_label = Column(String(512), nullable=False)
    from_owner_id = Column(Integer, nullable=False)
    to_owner_id = Column(Integer, nullable=False)
    transferred_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class TakeoverRequest(BaseModel):
    expected_owner_id: int = Field(gt=0)
    confirm: StrictBool


scan_lock = asyncio.Lock()
manual_scans = set()
scan_progress = {}
_scheduler_wakeup = None
POLL_SECONDS = 20
TEMPORARY_STATES = {"busy", "preview_active", "checking"}


def temporary_browser_state(exc):
    return exc.status_code == 428 and (exc.headers or {}).get("X-Collector-State") in TEMPORARY_STATES


class CreateMonitorTaskRequest(BaseModel):
    platform: str = "douyin"
    task_type: str = "keyword"  # keyword | account | video
    target_value: str = Field(min_length=1, max_length=2048)
    city_filter: str = Field("", max_length=64)


class ImportLeadItem(BaseModel):
    commented_at: Optional[str] = None
    platform: str = "douyin"
    source_video_title: str = "手动导入同城视频"
    source_video_url: str = ""
    author_name: str
    content: str


class BatchImportRequest(BaseModel):
    items: List[ImportLeadItem] = Field(min_length=1, max_length=20)


class UpdateLeadRequest(BaseModel):
    status: Optional[str] = None
    assigned_to_id: Optional[int] = None
    selected_reply: Optional[str] = None
    follow_up_notes: Optional[str] = None


class DMSimulateRequest(BaseModel):
    user_name: str = "抖音潜在客户"
    message: str


class DouyinWebhookPayload(BaseModel):
    commented_at: Optional[str] = None
    token: str = ""
    event_type: str = "dm"  # dm | comment
    user_id: str = "dy_guest"
    user_name: str = "抖音用户"
    content: str
    video_title: str = ""
    video_url: str = ""


@router.get("/dashboard/stats")
def dashboard_stats(
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    store = get_or_create_store(db)
    llm_cfg = resolve_llm_config(store)

    customers=one_per_customer(db.query(Lead).filter(visible(_))).with_entities(Lead.id).statement
    total_leads = db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).scalar() or 0
    a_leads = db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.intent_level == "A").scalar() or 0
    b_leads = db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.intent_level == "B").scalar() or 0
    c_leads = db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.intent_level == "C").scalar() or 0
    contacted = db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.status.in_(["contacted","wechat_added","visited","replied","booked","won"])).scalar() or 0
    wechat_added = db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.status.in_(["wechat_added", "visited"])).scalar() or 0
    visited = db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.status == "visited").scalar() or 0
    total_videos = db.query(func.count(VideoTask.id)).scalar() or 0
    active_tasks = db.query(func.count(VideoWatch.task_id)).filter(VideoWatch.next_run!=datetime.max).scalar() or 0
    dm_count = db.query(func.count(DMMessage.id)).filter(DMMessage.direction == "inbound",DMMessage.user_id!="sim_user").scalar() or 0
    online_accounts = db.query(func.count(SocialAccount.id)).filter(SocialAccount.status == "online").scalar() or 0

    # Match the customer-level totals. Count each tag once per customer.
    tags = Counter()
    all_tags = db.query(Lead.scene_tags).filter(Lead.id.in_(customers)).all()
    for (tag_str,) in all_tags:
        parts = re.split(r"[,，、;；\n]+", tag_str or "")
        tags.update({tag.strip() for tag in parts if tag.strip()})
    scene_counts = dict(sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))[:6])

    # 近7天趋势统计
    today = datetime.utcnow().date()
    trend_labels = []
    trend_total = []
    trend_high = []
    all_leads_dates = db.query(Lead.created_at, Lead.intent_level).filter(Lead.id.in_(customers)).all()
    for offset in range(6, -1, -1):
        day = today - timedelta(days=offset)
        trend_labels.append(day.strftime("%m-%d"))
        day_total = sum(1 for dt, _ in all_leads_dates if dt and dt.date() == day)
        day_high = sum(1 for dt, lvl in all_leads_dates if dt and dt.date() == day and lvl in ("A", "B"))
        trend_total.append(day_total)
        trend_high.append(day_high)

    # 最新高意向线索 Top 5
    hot_leads = (
        db.query(Lead,CommentStamp.published).join(CommentStamp,CommentStamp.lead_id==Lead.id)
        .filter(visible(_),Lead.intent_level.in_(["A","B"]),Lead.status=="pending",
                CommentStamp.published>=datetime.utcnow()-timedelta(hours=1))
        .order_by(CommentStamp.published.desc(),Lead.intent_score.desc(),Lead.id.desc())
        .limit(5)
        .all()
    )
    recent_hot_leads = [
        {
            "id": l.id,
            "platform": l.platform,
            "author_name": l.author_name,
            "content": l.content,
            "intent_level": l.intent_level,
            "intent_score": l.intent_score,
            "scene_tags": l.scene_tags,
            "status": l.status,
            "commented_at":published.isoformat()+"Z",
            "created_at": l.created_at.isoformat() if l.created_at else "",
        }
        for l,published in hot_leads
    ]

    return {
        "store_name": store.store_name,
        "city": store.city,
        "llm_connected": bool(llm_cfg["api_key"]),
        "llm_model": llm_cfg["model"],
        "total_leads": total_leads,
        "high_intent_leads": a_leads + b_leads,
        "a_leads": a_leads,
        "b_leads": b_leads,
        "c_leads": c_leads,
        "contacted": contacted,
        "wechat_added": wechat_added,
        "visited": visited,
        "total_videos": total_videos,
        "active_tasks": active_tasks,
        "dm_count": dm_count,
        "online_accounts": online_accounts,
        "scene_distribution": scene_counts,
        "trend_7d": {
            "labels": trend_labels,
            "total": trend_total,
            "high_intent": trend_high,
        },
        "recent_hot_leads": recent_hot_leads,
        "platforms": [
            {"name": "抖音", "key": "douyin", "status": "授权采集" if store.douyin_collector_url or settings.DOUYIN_COLLECTOR_URL else "浏览器 / 公开作品", "leads": db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.platform == "douyin").scalar() or 0},
            {"name": "小红书", "key": "xiaohongshu", "status": "授权导入", "leads": db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.platform == "xiaohongshu").scalar() or 0},
            {"name": "快手", "key": "kuaishou", "status": "未接入", "leads": db.query(func.count(Lead.id)).filter(Lead.id.in_(customers)).filter(Lead.platform == "kuaishou").scalar() or 0},
        ],
    }


def task_state(task, source, watch, last):
    if task.platform != "douyin":
        return "unsupported"
    if task.id in manual_scans or (watch and watch.result == "扫描中"):
        return "scanning"
    if watch:
        # A manual trial can fail after login on an already paused task.
        # The latest scan result and the schedule are independent.
        if last and last.outcome == "error" and last.message[:240] == watch.result:
            return "error"
        if watch.next_run == datetime.max:
            return "verification"
        return "scheduled"
    if source:
        return "paused"
    return "error" if last and last.outcome == "error" else "manual"


@router.get("/radar/tasks")
def list_monitor_tasks(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scores=keyword_stats(db)
    options={o.task_id:o for o in db.query(WatchPolicy)}
    tasks = db.query(MonitorTask).order_by(MonitorTask.id.desc()).all()
    windows={r.task_id:r.minutes for r in db.query(FreshWindow)}
    policies = {r.task_id:r.minutes for r in db.query(SchedulePolicy)}
    rules = {r.task_id:r.terms for r in db.query(CommentRule)}
    sources = {c.task_id:c for c in db.query(AutoSource)}
    watches = {w.task_id:w for w in db.query(VideoWatch)}
    owners = {uid:name for uid, name in db.query(User.id, User.display_name)}
    last_ids = select(func.max(ScanLog.id)).where(ScanLog.outcome != "transfer").group_by(ScanLog.task_id)
    latest = {r.task_id:r for r in db.query(ScanLog).filter(ScanLog.id.in_(last_ids))}
    rows = []
    for task in tasks:
        tid = task.id
        watch, source, last = watches.get(tid), sources.get(tid), latest.get(tid)
        enabled = bool(watch and watch.next_run != datetime.max)
        owner = source.owner_id if source else None
        can_manage = user.role=="admin" and (not source or user.id==owner)
        state = task_state(task, source, watch, last)
        rows.append({
            "auto": enabled,
            "keywords":scores.get(tid,[])[:12],
            "expand":bool(options.get(tid) and options[tid].expand),
            "state": state,
            "progress": scan_progress.get(tid,"") if state=="scanning" else "",
            "block_reason": block_reason(watch.result) if state=="verification" else "",
            "owner_id": owner,
            "owner_name": owners.get(owner, "已停用管理员" if source else ""),
            "can_manage": can_manage,
            "can_takeover": bool(source and user.role == "admin" and user.id != owner),
            "result": watch.result if watch else ("已暂停" if source else (last.message if last else "")),
            "last_attempt_at": last.ended.isoformat()+"Z" if last else None,
            "last_result": last.message if last else "",
            "last_outcome": last.outcome if last else "",
            "next_run": watch.next_run.isoformat()+"Z" if enabled else "",
            "recent_minutes": windows.get(tid,0),
            "minutes": policies.get(tid, 5 if task.task_type == "keyword" else 15),
            "terms": rules.get(tid, ""),
            "mode": source.mode if source else "",
            "resolved": source.resolved if source else "",
            "id": tid,
            "platform": task.platform,
            "task_type": task.task_type,
            "target_value": task.target_value,
            "city_filter": task.city_filter,
            "search_query": search_query(task.target_value,task.city_filter) if task.task_type == "keyword" else "",
            "is_active": enabled if source or watch else task.is_active,
            "total_leads": task.total_leads,
            "last_run_at": task.last_run_at.isoformat() if task.last_run_at else None,
        })
    return rows


@router.post("/radar/tasks")
async def create_monitor_task(
    req: CreateMonitorTaskRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if req.platform != "douyin":
        raise HTTPException(422,"该平台尚未接入真实数据源，请使用手动导入")
    store = get_or_create_store(db)
    city = task_city(req.city_filter, store.city)
    if req.task_type == "video":
        value = video_url(req.target_value)
        if not value:
            raise HTTPException(422,"请粘贴抖音视频链接或短链接")
    elif req.task_type == "keyword":
        value = keyword(req.target_value)
    elif req.task_type == "account" and (store.douyin_collector_url or settings.DOUYIN_COLLECTOR_URL):
        value = req.target_value.strip()
        if not value or len(value) > 256:
            raise HTTPException(422, "请填写有效账号")
    else:
        raise HTTPException(422, "请选择关键词或视频，账号监控需要授权采集服务")
    async with scan_lock:
        if req.task_type=="keyword":city=effective_city(value,city)
        if find_task(db, req.task_type, value, city):
            raise HTTPException(409, "已存在相同监控任务，请在任务列表中查看")
        task = MonitorTask(platform="douyin",task_type=req.task_type,target_value=value,city_filter=city)
        db.add(task)
        db.commit()
        db.refresh(task)
        return {"id": task.id, "message": "监控任务创建成功"}


@router.post("/radar/tasks/{task_id}/takeover")
async def take_over_task(
    task_id: int,
    req: TakeoverRequest,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from backend.routers import collector
    collector.local(request, user)
    if not req.confirm:
        raise HTTPException(422, "请确认接管任务，原浏览器登录不会随任务移交")
    async with scan_lock:
        task = db.get(MonitorTask, task_id)
        source = db.get(AutoSource, task_id)
        if not task or not source:
            raise HTTPException(404, "未找到自动采集任务")
        previous = source.owner_id
        if previous == user.id or req.expected_owner_id != previous:
            raise HTTPException(409, "任务负责人已变化，请刷新列表后重试")
        release = source.mode == "browser" and not db.query(AutoSource.task_id).join(
            VideoWatch, VideoWatch.task_id == AutoSource.task_id
        ).filter(AutoSource.owner_id == previous, AutoSource.mode == "browser",
                 AutoSource.task_id != task_id, VideoWatch.next_run != datetime.max).first()
        source.owner_id = user.id
        task.is_active = False
        set_watch(db, task_id, False)
        db.add(TaskTransfer(task_id=task_id, task_label=task.target_value,
                            from_owner_id=previous, to_owner_id=user.id))
        old_user = db.get(User, previous)
        outgoing = old_user.display_name if old_user else "原管理员"
        record_scan(db,task_id,"transfer",f"{outgoing}（#{previous}）→ {user.display_name}（#{user.id}）接管任务，已暂停")
        db.commit()
        if release:
            await asyncio.get_running_loop().run_in_executor(
                collector.worker, collector.release_previous_window, previous)
        return {"id": task_id, "auto": False, "owner_id": user.id, "state": "paused"}


@router.delete("/radar/tasks/{task_id}")
async def delete_monitor_task(
    task_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    async with scan_lock:
        task = db.get(MonitorTask, task_id)
        if not task:
            raise HTTPException(404, "任务不存在")
        check_owner(db,task_id,_)
        set_watch(db,task_id,False)
        for table in (WorkVolume,WorkActivity,Acquisition,FreshWindow,WatchPolicy,ScanMetric,SchedulePolicy, ScanLog, RecentBatch, CommentRule, SearchWork, AutoSource):
            db.query(table).filter_by(task_id=task_id).delete()
        db.delete(task)
        db.commit()
        return {"ok": True}


@router.post("/radar/tasks/{task_id}/run")
async def run_monitor_task(
    task_id: int,
    limit: int = Query(default=6, ge=1, le=50),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if task_id in scan_progress or task_id in manual_scans:
        raise HTTPException(409,"该任务正在扫描，请等待本次结果")
    async with scan_lock:
        if not db.get(MonitorTask,task_id):
            raise HTTPException(404, "任务不存在")
        check_owner(db,task_id,_)
        manual_scans.add(task_id)
        try:
            result=await scan_video(task_id,limit,db)
        except Exception as exc:
            db.rollback()
            error = exc if isinstance(exc,HTTPException) else HTTPException(500,"扫描失败，请检查服务配置")
            if temporary_browser_state(error):
                # No scan started. Keep any existing schedule or login hold intact.
                raise error
            hold = error.status_code == 428
            record_scan(db,task_id,"hold" if hold else "error",str(error.detail))
            row=db.get(VideoWatch,task_id)
            if row or hold or db.get(AutoSource,task_id):
                if not row:
                    row=VideoWatch(task_id=task_id,next_run=datetime.max)
                    db.add(row)
                row.result=str(error.detail)[:240]
                if hold:
                    row.next_run=datetime.max
            db.commit()
            raise error
        finally:
            manual_scans.discard(task_id)
        message=result.get("summary","")+f"新增 {result['collected']} 条，高意向 {result['high_intent']} 条"
        record_scan(db,task_id,"ok",message)
        row=db.get(VideoWatch,task_id)
        if row and row.next_run==datetime.max:
            # A manual test must never silently restart an automatic schedule.
            set_watch(db,task_id,False)
        elif row:
            row.result=message
            row.next_run=datetime.utcnow()+scan_interval(db,task_id)
        db.commit()
        return result


def check_owner(db,task_id,user):
    if user.role!="admin":raise HTTPException(403,"仅管理员可操作采集任务")
    config=db.get(AutoSource,task_id)
    if config and (config.owner_id!=user.id or user.role!="admin"):
        raise HTTPException(403,"仅当前负责人可操作此任务，其他管理员可先确认接管")


async def scan_video(task_id,limit,db,*,scheduled=False):
    def progress(message):
        scan_progress[task_id]=message
    progress("正在检查采集来源和账号状态")
    try:
        return await _scan_video(task_id,limit,db,scheduled,progress)
    finally:
        scan_progress.pop(task_id,None)


async def _scan_video(task_id,limit,db,scheduled,progress):
    import time
    started=time.monotonic()
    task = db.query(MonitorTask).filter(MonitorTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="监控任务不存在")

    store = get_or_create_store(db)
    collector_url = store.douyin_collector_url or settings.DOUYIN_COLLECTOR_URL
    collector_token = store.douyin_collector_token or settings.DOUYIN_COLLECTOR_TOKEN

    if task.platform!="douyin":
        raise HTTPException(422,"该平台尚未接入真实数据源")
    config=db.get(AutoSource,task_id)
    if not collector_url and task.task_type!="video" and not (config and task.task_type=="keyword"):
        raise HTTPException(422,"关键词和账号监控需要配置采集节点，请先用指定视频链接")
    searched=[]
    search_summary=""
    option=db.get(WatchPolicy,task_id)
    query=search_query(task.target_value,task.city_filter or store.city) if task.task_type=="keyword" else ""
    errors=Counter()
    source=task.target_value if task.task_type=="video" else ""
    if config and config.mode=="api" and not collector_url:
        raise HTTPException(422,"授权采集服务未配置，未切换其他来源")
    if config:
        admin=db.get(User,config.owner_id)
        if not admin or not admin.is_active or admin.role!="admin":
            raise HTTPException(403,"任务负责人已停用，请由其他管理员接管")
    try:
        if config and config.mode=="browser":
            from backend.routers import collector
            await collector.check_browser(config.owner_id,scheduled=scheduled)
            collector_url=""
            if task.task_type=="keyword":
                progress("正在等待搜索页显示作品链接")
                query=rotation(query,option,keyword_stats(db,task_id).get(task_id,[]) if option and option.expand else ())
                cutoff=datetime.utcnow()-timedelta(days=3)
                visited=History((w.url,w.checked.isoformat()) for w in db.query(SearchWork).filter(
                    SearchWork.task_id==task_id,SearchWork.checked>=cutoff).order_by(SearchWork.checked.desc()).limit(120))
                hot=set(url for url, in db.query(Lead.source_video_url).join(CommentStamp,CommentStamp.lead_id==Lead.id).filter(
                    Lead.source_video_url.in_(list(visited)),Lead.intent_level=="A",CommentStamp.published>=cutoff))
                visited.expanded_trial=not scheduled
                visited.featured=sorted(hot,key=visited.get)
                now=datetime.utcnow()
                activity=db.query(WorkActivity).filter_by(task_id=task_id).filter(WorkActivity.checked>=cutoff).order_by(WorkActivity.checked).all()
                volumes={v.url:v for v in db.query(WorkVolume).filter_by(task_id=task_id).filter(WorkVolume.checked>=now-timedelta(days=1))}
                visited.active=rank_activity(activity,volumes,now)
                visited.cooling={a.url for a in activity if a.quiet>=2 and a.checked>now-timedelta(minutes=min(360,30*2**min(4,a.quiet-2)))}
                recent=db.query(ScanMetric.fresh).filter_by(task_id=task_id).order_by(ScanMetric.id.desc()).limit(2).all()
                visited.stale=len(recent)==2 and not any(x[0] for x in recent)
                searched,raw_items,errors=await asyncio.get_running_loop().run_in_executor(
                    collector.worker,collector.search_comments,config.owner_id,query,limit,visited,progress)
                search_summary=getattr(visited,"search_summary","")
            else:
                progress("正在打开作品并读取评论")
                source,raw_items=await asyncio.get_running_loop().run_in_executor(
                    collector.worker,collector.auto_read,config.owner_id,task.target_value,limit)
                config.resolved=source
        elif collector_url:
            raw_items=await get_adapter(task.platform).collect_comments(target_value=task.target_value,task_type=task.task_type,
                city=task.city_filter or store.city,limit=limit,collector_url=collector_url,collector_token=collector_token)
        else:
            raw_items=await asyncio.to_thread(read_public_comments,task.target_value,limit)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502,"采集失败，请检查视频链接、内置浏览器或采集服务，亦可手动导入")
    detail="、".join(f"{reason} {n} 部" for reason,n in errors.items()) if errors else ""
    if task.task_type=="keyword":
        from backend.routers.collector import work_url
        for item in raw_items:
            canonical=work_url(str(item.get("source_video_url") or ""))
            if not canonical:
                raise HTTPException(422,"关键词采集服务需为每条评论返回抖音作品原链接 source_video_url")
            item["source_video_url"]=canonical
            if canonical not in searched:
                searched.append(canonical)
        for url in searched:
            if config and config.mode=="browser":
                activity=db.get(WorkActivity,(task_id,url)) or WorkActivity(task_id=task_id,url=url,quiet=0)
                newest=max((stamp for item in raw_items if item.get("source_video_url")==url and
                    (stamp:=comment_time(item.get("commented_at") or item.get("create_time")))),default=None)
                activity.checked=datetime.utcnow()
                if newest and newest>=activity.checked-timedelta(hours=24) and (not activity.newest or newest>activity.newest+timedelta(minutes=1)):
                    activity.quiet=0
                else:activity.quiet+=1
                if newest and (not activity.newest or newest>activity.newest):activity.newest=newest
                db.add(activity)
                samples=[item for item in raw_items if item.get("source_video_url")==url]
                hourly=sum(1 for item in samples if (ts:=comment_time(item.get("commented_at") or item.get("create_time")))
                           and activity.checked-timedelta(hours=1)<=ts<=activity.checked)
                db.merge(WorkVolume(task_id=task_id,url=url,checked=activity.checked,total=len(samples),hourly=hourly))
            db.merge(SearchWork(task_id=task_id,url=url,checked=datetime.utcnow()))
        if not raw_items and searched:
            db.commit()
            raise HTTPException(422,f"已检查 {len(searched)} 部作品，{detail or '未读取到可见评论'}。下轮将轮换检查")
    if not collector_url and not raw_items:
        raise HTTPException(422,"未读取到公开评论，可能暂无评论、需要登录或页面已变更，请使用授权采集或手动导入")

    rule=db.get(CommentRule,task_id)
    terms=rule.terms if rule else ""
    total=len(raw_items)
    lower=datetime.utcnow()-timedelta(hours=1)
    times=[comment_time(i.get("commented_at") or i.get("create_time")) for i in raw_items]
    fresh=sum(t is not None and t>=lower for t in times)
    unknown_time=times.count(None)
    progress(f"读取 {total} 条，正在筛选和去重")
    if raw_items:
        preview=[]
        for item in raw_items[:200]:
            text=str(item.get("content") or "")[:4096]
            stamp=comment_time(item.get("commented_at") or item.get("create_time"))
            preview.append(dict(content=text,time_label=str(item.get("time_label") or "")[:40],
                commented_at=stamp.isoformat()+"Z" if stamp else None,
                source=source or str(item.get("source_video_url") or "")[:512],
                matches=match_terms(text,terms),filtered=bool(terms)))
        db.merge(RecentBatch(task_id=task_id,captured=datetime.utcnow(),payload=json.dumps(preview,ensure_ascii=False)))
    policy=db.get(FreshWindow,task_id)
    window=policy.minutes if policy else 0
    if window:
        cutoff=datetime.utcnow().replace(microsecond=0)-timedelta(minutes=window)
        raw_items=[item for item,stamp in zip(raw_items,times) if stamp and stamp>=cutoff]
    eligible=len(raw_items)
    if terms:
        raw_items=[item for item in raw_items if match_terms(str(item.get("content") or ""),terms)]
    raw_items.sort(key=lambda x:comment_time(x.get("commented_at") or x.get("create_time")) or datetime.min,reverse=True)
    summary=f"读取 {total} 条，"+(f"命中 {len(raw_items)} 条，" if terms else "")
    if window:
        summary+=f"近 {window} 分钟 {eligible} 条，跳过历史 {total-eligible-unknown_time} 条，"
    if eligible and terms and not raw_items:
        summary+="评论均未匹配，未进入意向分析，可调整评论关键词，"
    stats=dict(read=total,eligible=eligible,excluded_time=total-eligible,matched=len(raw_items),works=len(searched),unread=sum(errors.values()) if errors else 0)
    created_count,high_intent_count=await save_comments(db,store,raw_items,
        source,task.platform,collector_url,max_new=limit,stats=stats,progress=progress,attribution=(task_id,query))
    if stats["duplicates"]:
        summary+=f"跳过重复 {stats['duplicates']} 条，"
    if stats["invalid"]:
        summary+=f"忽略空内容 {stats['invalid']} 条，"
    if stats["overflow"]:
        summary+=f"超出本次上限 {stats['overflow']} 条，"
    if created_count:
        summary+=f"模型判级 {created_count-stats['local_intent']} 条，"
        if stats["local_intent"]:
            summary+=f"本地规则 {stats['local_intent']} 条，"
        if stats["drafted"]:
            summary+=f"{stats['drafted']} 条有回复草稿，"
        if stats["local_reply"]:
            summary+=f"其中本地模板 {stats['local_reply']} 条，"
    if task.task_type=="keyword":
        summary=(search_summary+" · " if search_summary else "")+f"检查 {len(searched)} 部"+(f"（{detail}）" if detail else "")+" · "+summary
    task.last_run_at = datetime.utcnow()
    task.total_leads = (task.total_leads or 0) + created_count
    if option and option.expand:option.cursor+=1
    metric=ScanMetric(task_id=task_id,read=total,fresh=fresh,added=created_count,high=high_intent_count,
                      duplicates=stats["duplicates"],query=query)
    db.add(metric)
    elapsed=round(time.monotonic()-started,1)
    summary=f"{elapsed} 秒 · "+summary
    stats["seconds"]=elapsed
    if window!=60:summary+=f"近1小时 {fresh} 条，"
    stats.update(fresh=fresh,unknown_time=unknown_time)
    if unknown_time:
        summary+=f"时间不明 {unknown_time} 条，"
    if total and not fresh:
        previous=db.query(ScanMetric).filter_by(task_id=task_id).order_by(ScanMetric.id.desc()).limit(2).all()
        if len(previous)==2 and all(not m.fresh for m in previous):
            if not db.query(Alert).filter(Alert.kind=="stale",Alert.ref==task_id,Alert.created>=datetime.utcnow()-timedelta(hours=3)).first():
                db.add(Alert(kind="stale",ref=task_id))
    elif fresh:
        db.query(Alert).filter_by(kind="stale",ref=task_id).delete()
    db.flush()
    db.add(ScanDuration(metric=metric.id,seconds=round(elapsed)))
    db.commit()
    return {
        "ok": True,
        "collected": created_count,
        "summary": summary,
        "stats": stats,
        "high_intent": high_intent_count,
        "mode": "授权采集服务" if collector_url else ("登录浏览器" if config else "公开评论"),
    }


@router.post("/leads/import")
async def batch_import_leads(
    req: BatchImportRequest,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    store = get_or_create_store(db)
    if any(item.platform != "douyin" for item in req.items):
        raise HTTPException(422, "请选择对应平台的授权导入入口")
    created = 0
    for item in req.items:
        if not item.content.strip():
            continue
        analysis = await analyze_lead_intent(
            content=item.content,
            video_title=item.source_video_title,
            store=store,
        )
        replies = []
        if analysis["intent_level"] in ("A", "B"):
            replies = await generate_anti_ban_replies(
                comment=item.content,
                author_name=item.author_name,
                scene_tags=analysis["scene_tags"],
                store=store,
            )
        lead = Lead(
            platform=item.platform,
            source_type="import",
            source_video_title=item.source_video_title,
            source_video_url=item.source_video_url,
            author_name=item.author_name or "导入客户",
            content=item.content.strip(),
            intent_level=analysis["intent_level"],
            intent_score=analysis["intent_score"],
            scene_tags=analysis["scene_tags"],
            extracted_needs=analysis["extracted_needs"],
            ai_reason=analysis["ai_reason"],
            suggested_replies_json=json.dumps(replies, ensure_ascii=False),
            selected_reply=replies[0]["text"] if replies else "",
        )
        save_timed_lead(db,lead,comment_time(item.commented_at))
        created += 1
    db.commit()
    return {"ok": True, "imported": created}


@router.get("/leads/export")
def export_leads_csv(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    leads = db.query(Lead).filter(visible(_)).order_by(Lead.intent_score.desc(), Lead.id.desc()).all()
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Excel
    writer = csv.writer(buf)
    writer.writerow(["ID", "平台", "意向等级", "意向分", "用户昵称", "评论内容", "场景标签", "AI分析理由", "跟进状态", "推荐话术", "备注", "创建时间"])
    for l in leads:
        values=[
            l.id, l.platform, l.intent_level, l.intent_score, l.author_name,
            l.content, l.scene_tags, l.ai_reason, l.status, l.selected_reply,
            l.follow_up_notes, l.created_at.strftime("%Y-%m-%d %H:%M") if l.created_at else "",
        ]
        writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in values])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=ktv_leads_export.csv"},
    )


@router.get("/leads")
def list_leads(
    platform: Optional[str] = None,
    intent_level: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    video: Optional[str] = None,
    search_task: Optional[int] = None,
    focus:int=0,
    recent:int=0,
    offset: int = Query(0,ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(Lead).filter(visible(_))
    if platform and platform != "all":
        query = query.filter(Lead.platform == platform)
    if search_task:
        query=query.filter(Lead.source_video_url.in_(db.query(SearchWork.url).filter_by(task_id=search_task)))
    if video:
        query=query.filter(Lead.source_video_url==video)
    if intent_level=="jobs":
        query=query.filter(Lead.scene_tags.like("求职咨询%"))
    elif intent_level=="high":
        query=query.filter(Lead.intent_level.in_(["A","B"]))
    elif intent_level and intent_level != "all":
        query = query.filter(Lead.intent_level == intent_level)
    if status=="due":
        query=query.join(Follow,Follow.lead_id==Lead.id).filter(
            Follow.due<=datetime.utcnow(),~Lead.status.in_(("invalid","won"))).order_by(Follow.due.asc())
    elif status=="reached":
        query=query.filter(Lead.status.in_(["contacted","wechat_added","visited","replied","booked","won"]))
    elif status=="retained":
        query=query.filter(Lead.status.in_(["wechat_added","visited"]))
    elif status and status != "all":
        query = query.filter(Lead.status == status)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            (Lead.content.like(like)) | (Lead.author_name.like(like)) | (Lead.scene_tags.like(like))
        )

    query=query.outerjoin(CommentStamp,CommentStamp.lead_id==Lead.id)
    if recent:
        if recent not in (5,15,30,60,180,1440):
            raise HTTPException(422,"不支持的时间范围")
        query=query.filter(CommentStamp.published>=datetime.utcnow()-timedelta(minutes=recent)).order_by(CommentStamp.published.desc())
    query=query.filter(Lead.id==focus) if focus else one_per_customer(query,latest=bool(recent))
    leads=query.add_columns(CommentStamp.published).order_by(Lead.intent_score.desc(),Lead.id.desc()).offset(offset).limit(200).all()
    results = []
    rule=db.get(CommentRule,search_task) if search_task else None
    for l,published in leads:
        try:
            replies = json.loads(l.suggested_replies_json or "[]")
        except Exception:
            replies = []
        results.append(
            {
                "id": l.id,
                "platform": l.platform,
                "source_type": l.source_type,
                "demo": bool((l.source_video_url or "").startswith("https://www.douyin.com/video/745000000000000") and (l.author_id or "").startswith("dy_")),
                "commented_at":published.isoformat()+"Z" if published else None,
                "matched_terms":match_terms(l.content,rule.terms) if rule else [],
                "profile_id": l.author_id if l.source_type=="public_video" else "",
                "source_video_title": l.source_video_title,
                "source_video_url": l.source_video_url,
                "author_name": l.author_name,
                "content": l.content,
                "intent_level": l.intent_level,
                "intent_score": l.intent_score,
                "scene_tags": l.scene_tags,
                "extracted_needs": l.extracted_needs,
                "ai_reason": l.ai_reason,
                "suggested_replies": replies,
                "selected_reply": l.selected_reply,
                "status": l.status,
                "assigned_to_id": l.assigned_to_id,
                "assignee_name": l.assignee.display_name if l.assignee else None,
                "follow_up_notes": l.follow_up_notes,
                "created_at": l.created_at.isoformat() if l.created_at else "",
            }
        )
    return results


@router.patch("/leads/{lead_id}")
def update_lead(
    lead_id: int,
    req: UpdateLeadRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id,visible(current_user)).first()
    if not lead:
        raise HTTPException(status_code=404, detail="线索不存在")
    data = req.model_dump(exclude_unset=True)
    if current_user.role!="admin":
        if "assigned_to_id" in data:raise HTTPException(403,"仅管理员可以转交客户")
        if lead.assigned_to_id!=current_user.id:raise HTTPException(409,"请先认领客户，已由其他人跟进的客户无法修改")
    if "assigned_to_id" in data and data["assigned_to_id"] is not None:
        recipient=db.get(User,data["assigned_to_id"])
        if not recipient or not recipient.is_active:raise HTTPException(422,"接收人不存在或已停用")
    if "status" in data and data["status"] not in STAGES:
        raise HTTPException(422,"未知跟进阶段")
    if "assigned_to_id" in data and current_user.role!="admin":
        raise HTTPException(403,"仅管理员可转交")
    if "follow_up_notes" in data:
        note=(data["follow_up_notes"] or "").strip()
        if len(note)>2000:raise HTTPException(422,"备注最多 2000 字")
        data["follow_up_notes"]=note
        if note!=(lead.follow_up_notes or ""):
            if lead.follow_up_notes and not db.query(SalesNote.id).filter(SalesNote.lead_id.in_(
                    related(db,lead).with_entities(Lead.id).statement)).first():
                db.add(SalesNote(lead_id=lead.id,actor="原有备注",body=lead.follow_up_notes))
            db.add(SalesNote(lead_id=lead.id,actor=current_user.display_name,body=note or "已清空当前备注"))
    if "selected_reply" in data:
        lead.selected_reply=data.pop("selected_reply")
    if "status" in data and data["status"]!=lead.status:
        db.add(StageChange(lead_id=lead.id,actor=current_user.display_name,stage=data["status"]))
        if not lead.assigned_to_id and data["status"] not in ("pending","invalid"):
            data["assigned_to_id"]=current_user.id
    if data:
        target=related(db,lead)
        if current_user.role!="admin":target=target.filter(Lead.assigned_to_id==current_user.id)
        if not target.update(data,synchronize_session="fetch"):raise HTTPException(409,"跟进人已变化，请刷新")
    if data.get("status") in ("won","invalid"):
        db.query(Follow).filter(Follow.lead_id.in_(related(db,lead).with_entities(Lead.id).statement)).update({"due":None,"reminded":True},synchronize_session=False)
    db.commit()
    return {"ok": True}


@router.post("/leads/{lead_id}/claim")
def claim_lead(
    lead_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id,visible(current_user)).first()
    if not lead:
        raise HTTPException(status_code=404, detail="线索不存在")
    if lead.assigned_to_id and lead.assigned_to_id!=current_user.id:
        raise HTTPException(409,"已有同事跟进")
    count=related(db,lead).filter(or_(Lead.assigned_to_id.is_(None),Lead.assigned_to_id==current_user.id)).update(
        {"assigned_to_id":current_user.id},synchronize_session="fetch")
    if not count or count!=related(db,lead).count():
        db.rollback()
        raise HTTPException(409,"已有同事跟进，请刷新客户列表")
    db.commit()
    return {"ok": True, "assignee_name": current_user.display_name}


reviewing=set()


@router.post("/leads/{lead_id}/retry-intent")
async def retry_intent(lead_id:int,_:User=Depends(require_admin),db:Session=Depends(get_db)):
    """Review only pending rule-based decisions. Never replace edited sales data."""
    lead=db.get(Lead,lead_id)
    if not lead:
        raise HTTPException(404,"线索不存在")
    if lead_id in reviewing:
        raise HTTPException(409,"这条线索正在复核")
    if lead.status!="pending" or not (lead.ai_reason or "").startswith("本地规则 · "):
        raise HTTPException(409,"仅可复核由本地规则判级的待跟进线索")
    reviewing.add(lead_id)
    try:
        store=get_or_create_store(db)
        previous=lead.intent_level
        snapshot=(lead.ai_reason,lead.content,lead.status,lead.selected_reply,lead.suggested_replies_json)
        analysis=await analyze_lead_intent(content=lead.content,video_title=lead.source_video_title,
                                           store=store,strict=True)
        replies=[]
        if analysis["intent_level"] in ("A","B") and not lead.selected_reply and lead.suggested_replies_json in (None,"","[]"):
            replies=await generate_anti_ban_replies(comment=lead.content,scene_tags=analysis["scene_tags"],
                                                     store=store,strict=True)
        db.refresh(lead)
        if snapshot!=(lead.ai_reason,lead.content,lead.status,lead.selected_reply,lead.suggested_replies_json):
            raise HTTPException(409,"线索已更新，请刷新查看")
        for field in ("intent_level","intent_score","scene_tags","extracted_needs","ai_reason"):
            setattr(lead,field,analysis[field])
        if replies:
            lead.suggested_replies_json=json.dumps(replies,ensure_ascii=False)
            lead.selected_reply=replies[0]["text"]
        if lead.intent_level=="A" and previous!="A":
            stamp=db.get(CommentStamp,lead.id)
            lead._published=stamp.published if stamp else None
            notify_sales(None,db.connection(),lead)
        elif lead.intent_level!="A" and previous=="A":
            db.query(Alert).filter_by(kind="lead",ref=lead_id).delete()
        db.commit()
        return {"intent_level":lead.intent_level,"intent_score":lead.intent_score,"drafts":len(replies)}
    except ModelError as exc:
        raise HTTPException(exc.status_code,f"复核未完成，原判级已保留。{exc}") from None
    finally:
        reviewing.discard(lead_id)


@router.post("/leads/{lead_id}/regenerate-replies")
async def regenerate_replies(
    lead_id: int,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id,visible(_)).first()
    if not lead:
        raise HTTPException(status_code=404, detail="线索不存在")
    store = get_or_create_store(db)
    replies = await generate_anti_ban_replies(
        comment=lead.content,
        author_name=lead.author_name,
        scene_tags=lead.scene_tags,
        store=store,
    )
    lead.suggested_replies_json = json.dumps(replies, ensure_ascii=False)
    if replies:
        lead.selected_reply = replies[0]["text"]
    db.commit()
    return {"ok": True, "suggested_replies": replies}


@router.get("/dm/history")
def list_dm_history(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    msgs = db.query(DMMessage).order_by(DMMessage.id.desc()).limit(60).all()
    msgs.reverse()
    return [
        {
            "id": m.id,
            "user_name": m.user_name,
            "direction": m.direction,
            "content": m.content,
            "is_ai_reply": m.is_ai_reply,
            "created_at": m.created_at.isoformat() if m.created_at else "",
        }
        for m in msgs
    ]


@router.post("/dm/simulate")
async def simulate_dm_reply(
    req: DMSimulateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    store = get_or_create_store(db)
    inbound = DMMessage(
        platform="douyin",
        user_id="sim_user",
        user_name=req.user_name,
        direction="inbound",
        content=req.message.strip(),
        is_ai_reply=False,
    )
    db.add(inbound)

    reply_text = await generate_dm_auto_reply(req.message.strip(), store=store)
    outbound = DMMessage(
        platform="douyin",
        user_id="sim_user",
        user_name="AI金牌客服",
        direction="outbound",
        content=reply_text,
        is_ai_reply=True,
    )
    db.add(outbound)

    # 若私信意向强，自动同步写入线索 CRM
    analysis = await analyze_lead_intent(req.message.strip(), "抖音企业号私信", store=store)
    if analysis["intent_level"] in ("A", "B"):
        db.add(
            Lead(
                platform="douyin",
                source_type="demo",
                source_video_title="抖音企业号私信咨询",
                author_name=req.user_name,
                content=req.message.strip(),
                intent_level=analysis["intent_level"],
                intent_score=analysis["intent_score"],
                scene_tags=analysis["scene_tags"],
                extracted_needs=analysis["extracted_needs"],
                ai_reason=analysis["ai_reason"],
                selected_reply=reply_text,
                status="contacted",
            )
        )
    db.commit()
    return {"reply": reply_text, "intent": analysis}


@router.post("/webhooks/douyin")
async def douyin_enterprise_webhook(
    payload: DouyinWebhookPayload,
    db: Session = Depends(get_db),
):
    """抖音开放平台/企业号私信与评论 Webhook 接入端点"""
    if not settings.DOUYIN_WEBHOOK_TOKEN or payload.token != settings.DOUYIN_WEBHOOK_TOKEN:
        raise HTTPException(status_code=403, detail="Webhook Token 校验失败")
    store = get_or_create_store(db)
    if payload.event_type=="comment":
        url=video_url(payload.video_url)
        if not url or not payload.content.strip():
            raise HTTPException(422,"评论需提供视频链接和内容")
        async with scan_lock:
            if db.query(Lead.id).filter_by(source_video_url=url,author_id=payload.user_id,content=payload.content.strip()).first():
                return {"ok":True,"duplicate":True}
            analysis=await analyze_lead_intent(content=payload.content,video_title=payload.video_title,store=store)
            replies=[]
            if analysis["intent_level"] in ("A","B"):
                replies=await generate_anti_ban_replies(comment=payload.content,author_name=payload.user_name,scene_tags=analysis["scene_tags"],store=store)
            save_timed_lead(db,Lead(platform="douyin",source_type="comment",author_id=payload.user_id,author_name=payload.user_name,
                content=payload.content.strip(),source_video_url=url,source_video_title=payload.video_title,
                suggested_replies_json=json.dumps(replies,ensure_ascii=False),status="pending",
                **{k:analysis[k] for k in ("intent_level","intent_score","scene_tags","extracted_needs","ai_reason")}),comment_time(payload.commented_at))
            db.commit()
            return {"ok":True,"intent_level":analysis["intent_level"]}
    reply_text = ""
    if store.auto_reply_enabled:
        reply_text = await generate_dm_auto_reply(payload.content, store=store)
    db.add(
        DMMessage(
            platform="douyin",
            user_id=payload.user_id,
            user_name=payload.user_name,
            direction="inbound",
            content=payload.content,
            is_ai_reply=False,
        )
    )
    if reply_text:
        db.add(
            DMMessage(
                platform="douyin",
                user_id=payload.user_id,
                user_name="AI金牌客服",
                direction="outbound",
                content=reply_text,
                is_ai_reply=True,
            )
        )
    db.commit()
    return {"ok": True, "auto_reply": reply_text}


def check_schedule_duplicate(db, task):
    if task.task_type!="keyword":return
    from backend.task_config import query_key
    key=query_key(task.target_value,task.city_filter)
    others=db.query(MonitorTask).join(VideoWatch,VideoWatch.task_id==MonitorTask.id).filter(
        MonitorTask.platform==task.platform,MonitorTask.task_type=="keyword",MonitorTask.id!=task.id,
        VideoWatch.next_run!=datetime.max)
    for other in others:
        if query_key(other.target_value,other.city_filter)==key:
            raise HTTPException(409,f"任务 #{other.id} 正在检查相同搜索词，请先暂停它或调整关键词")

def set_watch(db, task_id, enabled):
    if enabled:
        check_schedule_duplicate(db,db.get(MonitorTask,task_id))
    db.query(Alert).filter(Alert.ref==task_id, Alert.kind.in_(("hold","error"))).delete()
    row = db.get(VideoWatch,task_id)
    if enabled:
        if not row:
            row = VideoWatch(task_id=task_id)
            db.add(row)
        row.next_run = datetime.utcnow()
        row.result = "等待自动扫描"
        wake = _scheduler_wakeup
        if wake is not None:
            # Both creation and resumption commit on the scheduler's event loop.
            # Wake only after the due row is visible to the scheduler's session.
            event.listen(db, "after_commit", lambda _: wake.set(), once=True)
    elif row:
        db.delete(row)


@router.post("/radar/tasks/{task_id}/watch")
async def watch(task_id:int,enabled:bool,_:User=Depends(get_current_user),db:Session=Depends(get_db)):
    async with scan_lock:
        task=db.get(MonitorTask,task_id)
        if not task or task.platform!="douyin" or (task.task_type!="video" and not (task.task_type=="keyword" and db.get(AutoSource,task_id))):
            raise HTTPException(422,"请在自动采集面板创建关键词或视频任务")
        check_owner(db,task_id,_)
        config=db.get(AutoSource,task_id)
        if enabled:check_schedule_duplicate(db,task)
        if enabled and config and config.mode=="browser":
            from backend.routers import collector
            try:
                await collector.check_browser(config.owner_id)
            except HTTPException as exc:
                if exc.status_code==428 and not temporary_browser_state(exc):
                    db.merge(VideoWatch(task_id=task_id,next_run=datetime.max,result=exc.detail))
                    record_scan(db,task_id,"hold",exc.detail)
                    db.commit()
                raise
        task.is_active=enabled
        row=db.get(VideoWatch,task_id)
        if not enabled or not row or row.next_run==datetime.max:
            set_watch(db,task_id,enabled)
        db.commit()
        return {"auto":enabled}


async def poll_videos():
    global _scheduler_wakeup
    wake = _scheduler_wakeup = asyncio.Event()
    try:
        await _poll_videos(wake)
    finally:
        if _scheduler_wakeup is wake:
            _scheduler_wakeup = None


async def _wait_for_work(wake):
    try:
        await asyncio.wait_for(wake.wait(), timeout=POLL_SECONDS)
    except asyncio.TimeoutError:
        pass


def network_retry(db,tid,exc):
    if exc.status_code!=428 or (exc.headers or {}).get("X-Collector-State")!="network_error":
        return False
    last=db.query(ScanLog).filter_by(task_id=tid).order_by(ScanLog.id.desc()).limit(2).all()
    return len(last)<2 or not all(x.outcome=="error" and x.message.startswith("网络连接异常，") for x in last)


async def _poll_videos(wake):
    import logging
    with SessionLocal() as db:
        for paused in db.query(VideoWatch).filter_by(next_run=datetime.max):
            # An older version also paused manual tests when the browser was
            # busy. Do not silently start them or recreate verification alerts.
            last = db.query(ScanLog).filter_by(task_id=paused.task_id).filter(
                ScanLog.outcome != "transfer").order_by(ScanLog.id.desc()).first()
            if (block_reason(paused.result) in TEMPORARY_STATES or
                    (last and last.outcome == "error" and last.message[:240] == paused.result)):
                continue
            if not db.query(Alert.id).filter_by(kind="hold",ref=paused.task_id).first():
                db.add(Alert(kind="hold",ref=paused.task_id))
        db.query(VideoWatch).filter_by(result="扫描中").update(dict(result="服务重启，等待重试",next_run=datetime.utcnow()))
        db.commit()
    while True:
        # Clear before taking the due-ID snapshot. Commits during a scan wake
        # the next pass; the lock and conditional claim prevent duplicate scans.
        wake.clear()
        try:
            with SessionLocal() as db:
                db.query(Alert).filter(Alert.created<datetime.utcnow()-timedelta(days=7)).delete()
                db.query(WorkVolume).filter(WorkVolume.checked<datetime.utcnow()-timedelta(days=7)).delete()
                db.query(WorkActivity).filter(WorkActivity.checked<datetime.utcnow()-timedelta(days=7)).delete()
                db.query(ScanDuration).filter(~ScanDuration.metric.in_(select(ScanMetric.id).where(ScanMetric.at>=datetime.utcnow()-timedelta(days=30)))).delete(synchronize_session=False)
                db.query(ScanMetric).filter(ScanMetric.at<datetime.utcnow()-timedelta(days=30)).delete()
                db.query(ScanLog).filter(ScanLog.ended<datetime.utcnow()-timedelta(days=7)).delete()
                db.commit()
                if db.query(RecentBatch).filter(RecentBatch.captured<datetime.utcnow()-timedelta(hours=24)).delete():
                    db.commit()
                ids=[i for i, in db.query(VideoWatch.task_id).filter(VideoWatch.next_run<=datetime.utcnow()).all()]
            for i in ids:
                async with scan_lock:
                    with SessionLocal() as db:
                        source=db.get(AutoSource,i)
                        if source and source.mode=="browser":
                            from backend.routers import collector
                            if collector.preview_active():
                                continue
                        now=datetime.utcnow()
                        interval=scan_interval(db,i)
                        claimed=db.query(VideoWatch).filter(VideoWatch.task_id==i,VideoWatch.next_run<=now).update(
                            dict(next_run=now+interval,result="扫描中"))
                        db.commit()
                        if not claimed:
                            continue
                        outcome="ok"
                        try:
                            info=await scan_video(i,50,db,scheduled=True)
                            result=info.get("summary","")+"新增 {} 条，高意向 {} 条".format(info["collected"],info["high_intent"])
                        except HTTPException as e:
                            db.rollback()
                            if temporary_browser_state(e):
                                # Another preview may start between claiming a task and
                                # entering Chrome. Retry without recording a failed scan.
                                db.query(VideoWatch).filter_by(task_id=i).update(dict(
                                    next_run=datetime.utcnow()+timedelta(seconds=POLL_SECONDS),
                                    result="浏览器暂忙，稍后自动重试",
                                ))
                                db.commit()
                                continue
                            outcome="hold" if e.status_code==428 else "error"
                            result=str(e.detail)[:220]
                            if network_retry(db,i,e):
                                outcome="error"
                                result="网络连接异常，将按任务间隔自动重试"
                                db.query(VideoWatch).filter_by(task_id=i).update(dict(next_run=datetime.utcnow()+interval))
                            elif e.status_code==428:
                                db.query(VideoWatch).filter_by(task_id=i).update(dict(next_run=datetime.max))
                            if e.status_code==409:
                                db.query(VideoWatch).filter_by(task_id=i).update(dict(next_run=datetime.utcnow()+timedelta(minutes=2)))
                        except Exception:
                            db.rollback()
                            outcome="error"
                            result="扫描失败，请检查服务配置"
                        record_scan(db,i,outcome,result)
                        values=dict(result=result)
                        if outcome=="ok":
                            values["next_run"]=datetime.utcnow()+scan_interval(db,i)
                        db.query(VideoWatch).filter_by(task_id=i).update(values)
                        db.commit()
        except Exception:
            logging.exception("video watch failed")
        await _wait_for_work(wake)


async def save_comments(db,store,raw_items,source,platform,collector_url,*,max_new=None,stats=None,progress=None,attribution=None):
    if stats is None:
        stats={}
    stats.update(duplicates=0,invalid=0,overflow=0,local_intent=0,local_reply=0,drafted=0)
    created_count = 0
    high_intent_count = 0

    seen=set()
    pending=[]
    for item in raw_items:
        content=str(item.get("content") or "").strip()
        author_name=str(item.get("author_name") or "社媒用户").strip()
        uid=str(item.get("author_id") or "")[:128]
        url=source or str(item.get("source_video_url") or "")[:512]
        key=(uid or author_name,url,content)
        if not content:
            stats["invalid"]+=1
            continue
        if key in seen:
            stats["duplicates"]+=1
            continue
        seen.add(key)
        identity=Lead.author_id==uid if uid else Lead.author_name==author_name
        published=comment_time(item.get("commented_at") or item.get("create_time"))
        existing=db.query(Lead.id).filter(Lead.platform==platform,identity,Lead.source_video_url==url,Lead.content==content).first()
        if existing:
            stats["duplicates"]+=1
            if published and not db.get(CommentStamp,existing.id):
                db.add(CommentStamp(lead_id=existing.id,published=published))
            continue

        if max_new is not None and len(pending)>=max_new:
            stats["overflow"]+=1
            continue
        pending.append((item, content, author_name, uid, url, published))

    # Wait for all remote calls before flushing any new rows. SQLite must
    # remain available for sales notes while background scans are in flight.
    if progress and pending:
        progress(f"去重后 {len(pending)} 条待处理，正在分析意向并生成回复草稿")
    limit=asyncio.Semaphore(3)
    async def analyze(entry):
        item, content, author_name, *_ = entry
        async with limit:
            analysis = await analyze_lead_intent(
                content=content, video_title=item.get("source_video_title",""), store=store)
            replies=[]
            if analysis["intent_level"] in ("A", "B"):
                replies = await generate_anti_ban_replies(
                    comment=content,author_name=author_name,scene_tags=analysis["scene_tags"],store=store)
            return analysis, replies

    results=await asyncio.gather(*(analyze(entry) for entry in pending))
    if progress:
        progress("正在保存本次结果")
    for entry, (analysis, replies) in zip(pending,results):
        stats["local_intent"]+=int(analysis["ai_reason"].startswith("本地规则 · "))
        if replies:
            stats["drafted"]+=1
            stats["local_reply"]+=int(replies[0].get("style","").startswith("本地模板 · "))
        item, content, author_name, uid, url, published=entry
        if analysis["intent_level"] in ("A","B"):
            high_intent_count+=1
        lead = Lead(
            platform=platform,
            source_type="comment" if collector_url else "public_video",
            source_video_title=item.get("source_video_title", ""),
            source_video_url=url,
            author_name=author_name,
            author_id=uid,
            content=content,
            intent_level=analysis["intent_level"],
            intent_score=analysis["intent_score"],
            scene_tags=analysis["scene_tags"],
            extracted_needs=analysis["extracted_needs"],
            ai_reason=analysis["ai_reason"],
            suggested_replies_json=json.dumps(replies, ensure_ascii=False),
            selected_reply=replies[0]["text"] if replies else "",
            status="pending",
        )
        save_timed_lead(db,lead,published)
        if attribution and uid not in GUESTS and uid!="self" and published and lead.intent_level in ("A","B") and lead.status=="pending":
            previous=db.query(Lead.id).filter(Lead.platform==platform,Lead.author_id==uid,Lead.id<lead.id,Lead.intent_level.in_(("A","B"))).first()
            if not previous:db.add(Acquisition(lead_id=lead.id,task_id=attribution[0],word=attribution[1]))
        created_count += 1

    return created_count,high_intent_count

class FollowRequest(BaseModel):
    due:Optional[str]=None
    cents:Optional[int]=Field(None,ge=0,le=1000000000)


@router.post("/sales/customer/{lead_id}/plan")
def plan(lead_id:int,req:FollowRequest,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    from datetime import timezone
    lead=db.query(Lead).filter(Lead.id==lead_id,visible(user)).first()
    if not lead:raise HTTPException(404,"未找到可跟进客户")
    if user.role!="admin" and lead.assigned_to_id!=user.id:
        raise HTTPException(409,"请先认领客户")
    due=None
    if req.due:
        try:
            dt=datetime.fromisoformat(req.due.replace("Z","+00:00"))
            if not dt.tzinfo:raise ValueError
            due=dt.astimezone(timezone.utc).replace(tzinfo=None)
        except (ValueError,OverflowError):
            raise HTTPException(422,"时间格式不正确")
        if due<=datetime.utcnow() or lead.status in ("won","invalid"):
            raise HTTPException(422,"请选择未来的跟进时间，已成交或无效客户无需设置")
    if req.cents is not None and lead.status!="won":
        raise HTTPException(422,"标记已成交后才可记录金额")
    ids=related(db,lead).filter(visible(user)).with_entities(Lead.id).statement
    anchor=db.query(func.min(Lead.id)).filter(Lead.id.in_(ids)).scalar()
    db.query(Alert).filter(Alert.kind=="follow",Alert.ref.in_(ids)).delete(synchronize_session=False)
    db.merge(Follow(lead_id=anchor,due=due,cents=req.cents,reminded=False))
    db.commit()
    return {"ok":True}


@router.get("/operations")
def operations(request:Request,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    now=datetime.utcnow()
    start=(now+timedelta(hours=8)).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(hours=8)
    counts=db.query(func.sum(ScanMetric.read),func.sum(ScanMetric.fresh),
        func.sum(ScanMetric.added),func.sum(ScanMetric.duplicates)).filter(ScanMetric.at>=start).one()
    latest=db.query(func.max(ScanLog.ended)).filter_by(outcome="ok").scalar()
    watches=db.query(VideoWatch).filter(VideoWatch.next_run!=datetime.max).all()
    overdue=sum(1 for w in watches if w.next_run<now-timedelta(minutes=10))
    amount=db.query(func.sum(Follow.cents)).join(Lead,Lead.id==Follow.lead_id).filter(visible(user),Lead.status=="won").scalar()
    waiting=one_per_customer(db.query(Lead).join(CommentStamp,CommentStamp.lead_id==Lead.id).filter(
        visible(user),Lead.status=="pending",Lead.intent_level.in_(("A","B")),
        CommentStamp.published.between(now-timedelta(hours=1),now)),latest=True).count()
    due=db.query(Follow).join(Lead,Lead.id==Follow.lead_id).filter(
        visible(user),Follow.due<=now,~Lead.status.in_(("invalid","won"))).count()
    hourly=db.query(Acquisition).join(Lead,Lead.id==Acquisition.lead_id).filter(visible(user),Lead.status!="invalid",Acquisition.at>=now-timedelta(hours=1)).count()
    mean=db.query(func.avg(ScanDuration.seconds)).join(ScanMetric,ScanMetric.id==ScanDuration.metric).filter(ScanMetric.at>=now-timedelta(hours=1)).scalar()
    return dict(hourly=hourly,mean_seconds=round(mean,1) if mean is not None else None,waiting=waiting,due=due,active=len(watches),overdue=overdue,last=latest.isoformat()+"Z" if latest else None,
        read=counts[0] or 0,fresh=counts[1] or 0,added=counts[2] or 0,duplicates=counts[3] or 0,
        pool=db.query(SearchWork.url).filter(SearchWork.checked>=now-timedelta(days=3)).distinct().count(),
        cents=amount or 0,backup=getattr(request.app.state,"backup","未检查"),
        delivery=getattr(request.app.state,"delivery","未配置"),
        scheduler=bool(_scheduler_wakeup is not None))


class Delivery(Base):
    __tablename__="notice_delivery"
    alert_id=Column(Integer,primary_key=True)
    attempts=Column(Integer,default=0)
    sent=Column(DateTime)


async def notice_pass(app):
    now=datetime.utcnow()
    with SessionLocal() as db:
        for row in db.query(Follow).filter(Follow.due<=now,Follow.reminded==False).limit(100):
            db.add(Alert(kind="follow",ref=row.lead_id))
            row.reminded=True
        pending=db.query(Alert).join(Lead,Alert.ref==Lead.id).join(CommentStamp,CommentStamp.lead_id==Lead.id).filter(
            Alert.kind=="lead",Alert.created.between(now-timedelta(hours=1),now-timedelta(minutes=5)),
            CommentStamp.published>=now-timedelta(hours=1),Lead.status=="pending",Lead.assigned_to_id.is_(None))
        for row in pending:
            if not db.query(Alert).filter(Alert.ref==row.ref,Alert.kind=="claim",Alert.created>=row.created).first():
                db.add(Alert(kind="claim",ref=row.ref))
        db.commit()
        if not webhook():return
        available=sales_alerts(user=User(role="admin"),db=db)
        todo=[]
        for item in available:
            if item["time"]<(now-timedelta(minutes=10)).isoformat()+"Z":continue
            row=db.get(Delivery,item["id"])
            if not row or (not row.sent and row.attempts<3):todo.append(item)
        if not todo:return
    labels={"follow":"到期跟进","claim":"待认领","lead":"高意向咨询","error":"采集异常","hold":"采集暂停","stale":"评论时效异常"}
    counts=Counter(labels.get(x["kind"],"工作台提醒") for x in todo)
    sent=await send_notice("声浪获客 · "+"，".join(f"{k} {v} 条" for k,v in counts.items())+"。请登录工作台查看。")
    app.state.delivery="发送成功" if sent else "发送失败，请检查配置"
    with SessionLocal() as db:
        for item in todo:
            r=db.get(Delivery,item["id"]) or Delivery(alert_id=item["id"],attempts=0)
            r.attempts+=1
            if sent:r.sent=datetime.utcnow()
            db.add(r)
        db.commit()
