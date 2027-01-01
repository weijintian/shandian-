"""Operational records. These tables are additive and never rewrite historical comments."""
from datetime import datetime, timedelta
import asyncio
import logging
import os
from pathlib import Path
import shutil
import sqlite3
from urllib.parse import urlsplit
import httpx
from sqlalchemy import Column, Integer, String, DateTime, Boolean, and_, or_, func
from backend.database import Base, engine
from backend.models import Lead


class ScanMetric(Base):
    __tablename__="scan_metrics"
    id=Column(Integer,primary_key=True)
    task_id=Column(Integer,index=True)
    at=Column(DateTime,index=True,default=datetime.utcnow)
    read=Column(Integer)
    added=Column(Integer)
    high=Column(Integer)
    fresh=Column(Integer)
    duplicates=Column(Integer)
    query=Column(String(160))


class WatchPolicy(Base):
    __tablename__="watch_options"
    task_id=Column(Integer,primary_key=True)
    expand=Column(Boolean,default=False)
    cursor=Column(Integer,default=0)


class Follow(Base):
    __tablename__="sales_follow"
    lead_id=Column(Integer,primary_key=True)
    due=Column(DateTime,index=True)
    cents=Column(Integer)
    reminded=Column(Boolean,default=False)


def visible(user):
    demo=or_(Lead.source_type=="demo",
        and_(Lead.source_type=="dm",Lead.source_video_title=="抖音企业号私信咨询",func.coalesce(Lead.author_id,"")==""),
        and_(func.substr(Lead.author_id,1,3)=="dy_",Lead.source_video_url.startswith("https://www.douyin.com/video/745000000000000")))
    real=~func.coalesce(demo,False)
    if user.role=="admin":
        return real
    return and_(real,or_(Lead.assigned_to_id.is_(None),Lead.assigned_to_id==user.id))


def keyword_stats(db,task=None):
    q=db.query(ScanMetric.task_id,ScanMetric.query,func.count(ScanMetric.id),
        func.sum(ScanMetric.read),func.sum(ScanMetric.fresh),func.sum(ScanMetric.added),func.sum(ScanMetric.high)
        ).filter(ScanMetric.at>=datetime.utcnow()-timedelta(days=7),ScanMetric.query!="")
    if task is not None:q=q.filter(ScanMetric.task_id==task)
    result={}
    for tid,word,n,read,fresh,added,high in q.group_by(ScanMetric.task_id,ScanMetric.query):
        result.setdefault(tid,[]).append(dict(word=word,runs=n,read=read or 0,fresh=fresh or 0,added=added or 0,high=high or 0))
    for rows in result.values():
        rows.sort(key=lambda r:(r["high"]/(r["runs"]+2),r["added"]/(r["runs"]+2),r["fresh"]/(r["read"]+10)),reverse=True)
    return result


def rotation(text,option,stats=()):
    if not option or not option.expand:return text
    words=("","推荐","生日聚会","包厢","团建") if "ktv" in text.casefold() else ("","推荐","价格","预约")
    candidates=list(dict.fromkeys(text if not w or w in text else text+" "+w for w in words))
    # Reserve a bonus turn for a proven query without starving other terms.
    index=option.cursor%(len(candidates)+1)
    if index<len(candidates):return candidates[index]
    return next((r["word"] for r in stats if r["word"] in candidates and r["runs"]>=2 and r["high"]),text)


def choose(links,visited):
    # Keep a fixed scan budget. Rotate unseen links, one proven work and one oldest work.
    links=list(dict.fromkeys(links))
    if not visited:return links[:3]
    unseen=[url for url in links if url not in visited]
    old=sorted(visited,key=lambda url:visited[url])
    featured=getattr(visited,"featured",[])
    picks=[]
    picks_order=unseen[:1]+featured[:1]+old[:1]+unseen[1:]+old[1:]
    if getattr(visited,"stale",False) and unseen:
        picks_order=unseen+old
    for url in picks_order:
        if url not in picks:picks.append(url)
        if len(picks)==3:break
    return picks


class History(dict):
    pass


def backup_database(path,now=None):
    now=now or datetime.utcnow()
    db=Path(path)
    folder=db.parent/"backups"
    folder.mkdir(mode=0o700,exist_ok=True)
    target=folder/now.strftime("sales-%Y%m%d.sqlite")
    if target.exists():return target
    tmp=target.with_suffix(".partial")
    src=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)
    out=sqlite3.connect(tmp)
    try:
        src.backup(out,pages=256)
        if out.execute("pragma integrity_check").fetchone()!=("ok",):
            raise RuntimeError("backup integrity check failed")
    finally:
        out.close()
        src.close()
    tmp.chmod(0o600)
    tmp.replace(target)
    for old in sorted(folder.glob("sales-????????.sqlite"))[:-7]:
        old.unlink()
    return target


def webhook():
    value=os.getenv("SALES_WECOM_WEBHOOK","")
    try:
        u=urlsplit(value)
        if u.scheme=="https" and u.netloc=="qyapi.weixin.qq.com" and u.path=="/cgi-bin/webhook/send" and u.query.startswith("key=") and len(u.query)>4:
            return value
    except ValueError:pass
    return ""


async def send_notice(message):
    if not webhook():return False
    # No customer content, contact details, URLs or credentials in notifications or logs.
    try:
        async with httpx.AsyncClient(timeout=8,follow_redirects=False,trust_env=False) as client:
            response=await client.post(webhook(),json={"msgtype":"text","text":{"content":message}})
            return response.status_code==200 and response.json().get("errcode")==0
    except Exception:return False


async def maintain(app):
    from backend.routers.radar_leads_router import notice_pass
    last_check=datetime.min
    app.state.backup="检查中"
    app.state.delivery="待发送" if webhook() else "未配置"
    while True:
        now=datetime.utcnow()
        if now-last_check>timedelta(minutes=30):
            last_check=now
            try:
                path=engine.url.database
                if engine.dialect.name=="sqlite" and path and path!=":memory:":
                    result=await asyncio.to_thread(backup_database,path)
                    app.state.backup=result.stem[6:]
                else:app.state.backup="外部数据库"
            except Exception:
                app.state.backup="失败"
                logging.exception("Local backup failed")
        try:
            await notice_pass(app)
        except Exception:
            logging.exception("Notice check failed")
        await asyncio.sleep(30)
