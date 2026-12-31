"""Customer conversion and sales board, using the same scope as the CRM."""

from fastapi import APIRouter, Depends
from sqlalchemy import and_, case, func, or_, select, union_all
from sqlalchemy.orm import Session

from backend.operations import visible
from backend.auth import get_current_user
from backend.database import get_db
from backend.models import Lead, MonitorTask, User
from backend.routers.radar_leads_router import (
    AutoSource, GUESTS, SearchWork, one_per_customer,
)

router = APIRouter(prefix="/api/insights", tags=["效果分析"])
REACHED = ("contacted", "replied", "booked", "won", "wechat_added", "visited")
BOARD = ("pending", "contacted", "replied", "booked", "won")
STAGES = BOARD + ("wechat_added", "visited", "invalid")
METRICS = ("customers", "high", "reached", "won", "priority")


def _empty():
    return dict.fromkeys(METRICS, 0)


def _by_task(db,user):
    """Count distinct customers within each task's *own* source videos.

    A lead has a video URL, not a unique acquisition task. One video may match
    several searches. Never sum these rows to compute overall conversion.
    """
    video_url = func.coalesce(func.nullif(AutoSource.resolved, ""), MonitorTask.target_value)
    tasks = db.query(
        MonitorTask.id, MonitorTask.platform, MonitorTask.task_type,
        MonitorTask.target_value, MonitorTask.city_filter, video_url.label("video"),
    ).outerjoin(AutoSource, AutoSource.task_id == MonitorTask.id).filter(
        MonitorTask.task_type.in_(("keyword", "video")),
    ).order_by(MonitorTask.id).all()
    if not tasks:
        return []

    keyword_urls = select(
        MonitorTask.id.label("task_id"), MonitorTask.platform, SearchWork.url,
    ).join(SearchWork, SearchWork.task_id == MonitorTask.id).where(
        MonitorTask.task_type == "keyword",
    )
    video_urls = select(
        MonitorTask.id, MonitorTask.platform, video_url.label("url"),
    ).outerjoin(AutoSource, AutoSource.task_id == MonitorTask.id).where(
        MonitorTask.task_type == "video",
    )
    sources = union_all(keyword_urls, video_urls).subquery()
    # Mirror one_per_customer within each task, including anonymous comments.
    anon = case((or_(Lead.author_id.is_(None), Lead.author_id.in_(GUESTS)), Lead.id), else_=0)
    rank = func.row_number().over(
        partition_by=(sources.c.task_id, Lead.platform, Lead.author_id, anon),
        order_by=(Lead.intent_score.desc(), Lead.id.desc()),
    )
    matches = select(
        sources.c.task_id, Lead.intent_level, Lead.status, rank.label("pos"),
    ).select_from(sources).join(Lead, and_(
        Lead.source_video_url == sources.c.url, Lead.platform == sources.c.platform,
    )).where(sources.c.url != "",visible(user)).subquery()

    def tally(condition):
        return func.count().filter(condition)

    high = matches.c.intent_level.in_(("A", "B"))
    counts = db.execute(select(
        matches.c.task_id, func.count().label("customers"),
        tally(high).label("high"), tally(matches.c.status.in_(REACHED)).label("reached"),
        tally(matches.c.status == "won").label("won"),
        tally(and_(high, matches.c.status == "pending")).label("priority"),
    ).where(matches.c.pos == 1).group_by(matches.c.task_id))
    stats = {row.task_id: {key: getattr(row, key) for key in METRICS} for row in counts}
    result = [
        dict(
            task_id=t.id, platform=t.platform, kind=t.task_type, target=t.target_value,
            city=t.city_filter, video=t.video if t.task_type == "video" else "",
            **stats.get(t.id, _empty()),
        )
        for t in tasks
    ]
    return sorted(result, key=lambda row: (-row["high"], -row["customers"], row["task_id"]))


@router.get("")
def insights(_: User = Depends(get_current_user), db: Session = Depends(get_db)):
    customers = one_per_customer(db.query(Lead).filter(visible(_))).with_entities(Lead.id).statement
    rows = db.query(
        Lead.platform, Lead.status, func.count().label("customers"),
        func.count().filter(Lead.intent_level.in_(("A", "B"))).label("high"),
    ).filter(Lead.id.in_(customers)).group_by(Lead.platform, Lead.status)

    summary = _empty()
    platforms = {}
    stages = {name: dict(status=name, count=0, items=[]) for name in STAGES}
    for row in rows:
        platform = platforms.setdefault(row.platform, dict(platform=row.platform, **_empty()))
        if row.status in stages:
            stages[row.status]["count"] += row.customers
        for bucket in (summary, platform):
            bucket["customers"] += row.customers
            bucket["high"] += row.high
            if row.status in REACHED:
                bucket["reached"] += row.customers
            if row.status == "won":
                bucket["won"] += row.customers
            if row.status == "pending":
                bucket["priority"] += row.high

    # Preview at most three customers per active stage. Only fetch short text
    # from the selected rows; large reply drafts and private notes stay in CRM.
    if summary["customers"]:
        score = case((Lead.status == "pending", Lead.intent_score), else_=0)
        position = func.row_number().over(
            partition_by=Lead.status,
            order_by=(score.desc(), Lead.updated_at.desc(), Lead.id.desc()),
        )
        ranked = select(Lead.id, position.label("pos")).where(
            Lead.id.in_(customers), Lead.status.in_(BOARD),
        ).subquery()
        previews = db.query(
            Lead.id, Lead.status, Lead.author_name, Lead.intent_level,
            Lead.author_id, Lead.source_video_url,
            func.substr(Lead.content, 1, 100).label("excerpt"),
        ).join(ranked, ranked.c.id == Lead.id).filter(ranked.c.pos <= 3).order_by(ranked.c.pos)
        for row in previews:
            # Keep the same visible warning as the CRM for legacy fixtures.
            demo = (row.author_id or "").startswith("dy_") and (
                row.source_video_url or ""
            ).startswith("https://www.douyin.com/video/745000000000000")
            stages[row.status]["items"].append(dict(
                id=row.id, author_name=row.author_name, intent=row.intent_level,
                text=row.excerpt, demo=demo,
            ))
    return {
        "summary": summary,
        "stages": list(stages.values()),
        "platforms": sorted(platforms.values(), key=lambda row: -row["customers"]),
        "tasks": _by_task(db,_),
    }
