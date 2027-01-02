"""Local administrator controls for the embedded Chrome collector."""
import asyncio
import re
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Literal, Optional
from urllib.parse import urlsplit,quote
from backend.search_results import HOSTS as hostnames, work_url, wait_for_results, SEARCH_MESSAGES
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,Field
from backend.auth import require_admin
from backend.browser_status import blocked, detect_page, state_payload
from backend.desktop import for_owner
from backend.database import get_db
from backend.models import MonitorTask, StoreProfile
from backend.task_config import effective_city, find_task, keyword, search_query, task_city
from backend.routers import radar_leads_router as radar

router=APIRouter(prefix="/api/collector")
worker=ThreadPoolExecutor(max_workers=1)
STATE_TIMEOUT=5.0
SELF_PAGE="https://www.douyin.com/user/self"
from backend.embedded import ActiveTabUnavailable, display,Gesture,native_chrome
from fastapi import Response


def target(text):
    if not text.strip():
        return "https://www.douyin.com/"
    m=re.search(r'https://(?:[\w-]+\.)?(?:ies)?douyin\.com/[^\s]+',text.replace(chr(92)+":",":"))
    if m:
        u=urlsplit(m.group())
        if u.netloc in hostnames:
            pattern=r"/[\w-]+/?" if u.hostname=="v.douyin.com" else r"/(?:share/)?(?:video/\d+|note/\d+|user/[\w-]+)/?"
            path=re.fullmatch(pattern,u.path.strip("。，！）"))
            if path:
                return "https://"+u.netloc+path.group()
    raise HTTPException(422,"请粘贴抖音分享文本、作品链接或作者主页")

def shutdown():
    display.stop()


def _drive_desktop():
    # Route handlers need the sync Playwright event loop even when the
    # workbench tab is hidden and the operator is in the desktop viewer.
    if display.owner is None or (display.desktop is None and not native_chrome()):
        return
    page=display.current(display.owner)
    if page:
        try:
            page.wait_for_timeout(24)
        except Exception:
            if not page.is_closed():
                display.stop()


async def desktop_events():
    loop=asyncio.get_running_loop()
    while True:
        if display.desktop is None and (not native_chrome() or display.owner is None or preview_active()):
            await asyncio.sleep(.10 if native_chrome() else .25)
        else:
            await loop.run_in_executor(worker,_drive_desktop)


def release_previous_window(owner_id):
    """Close only the outgoing user's Chrome. No profile or cookies are moved."""
    if display.owner == owner_id:
        display.stop()


def preview_active():
    return getattr(display, "preview_active", False) is True


def ambiguous_state(uid):
    # Chromium may report every tab focused. The worker retains the tab
    # that stopped a scan. It may block a start but can never authorize it.
    page=display.attention
    if display.owner==uid and page is not None and page in display.context.pages:
        state=detect_page(page)
        if state in ("verification","network_error","login"):
            return state
    return "unknown"


def current_state(uid):
    try:
        page=display.current(uid,active=True)
        if native_chrome() and page is not None:
            attention=display.attention
            if attention is not None and attention!=page and not attention.is_closed():
                if detect_page(attention)=="verification":return "verification"
        state=detect_page(page)
        if not native_chrome() or state not in ("unknown","logged_in"):return state
        # Check open official tabs without navigating, focusing or reusing a cached login.
        candidates=[]
        for other in list(display.context.pages):
            if other==page or other.is_closed():continue
            parsed=urlsplit(other.url)
            if parsed.scheme!="https" or parsed.hostname not in ("www.douyin.com","douyin.com"):continue
            if parsed.path=="/user/self" or parsed.path.startswith("/search/"):
                candidates.append(other)
        for other in candidates[-4:]:
            signal=detect_page(other)
            if signal=="verification":return signal
            if signal=="logged_in" and state=="unknown":state=signal
        return state
    except ActiveTabUnavailable:
        return ambiguous_state(uid)
    except HTTPException as exc:
        if exc.status_code == 409:
            return "busy"
        raise


async def read_status(uid):
    """A slow page or a queued read is not evidence that the session expired."""
    try:
        return await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(worker, current_state, uid), timeout=STATE_TIMEOUT,
        )
    except asyncio.TimeoutError:
        return "checking"


async def check_browser(uid, *, scheduled=False):
    """New user starts require affirmative evidence. A schedule may reopen Chrome."""
    if preview_active():
        raise blocked("preview_active")
    state = await read_status(uid)
    if preview_active():
        raise blocked("preview_active")
    if state == "logged_in" or (scheduled and state in ("closed", "unknown")):
        return
    raise blocked(state)


def run(action,uid,url):
    if action=="status":
        return state_payload(current_state(uid),preview_active())
    display.authorize(uid)
    if preview_active():
        raise blocked("preview_active")
    if action=="view":
        try:
            current=display.current(uid,active=True)
        except ActiveTabUnavailable:
            # Let the desktop owner select the correct tab after reconnecting.
            return state_payload(ambiguous_state(uid))
        if not current or current.url=="about:blank":
            # Start on the official self page where the account controls stay
            # visible even with the avatar menu closed. Reuse any open page.
            display.navigate(uid,SELF_PAGE)
        elif detect_page(current)=="network_error" and not display.desktop:
            display.navigate(uid,"https://www.douyin.com/")
    if action=="close":
        shutdown()
    if action=="open":
        display.navigate(uid,url)
    page=display.current(uid,active=True)
    if not page:
        return state_payload("closed")
    work=work_url(page.url)
    state=state_payload(current_state(uid) if native_chrome() else detect_page(page),preview_active())
    state.update(url=work,title=page.title()[:120] if work else "")
    if action=="read":
        if not state["ready"]:
            raise blocked(state["login_state"])
        if not work:
            raise HTTPException(422,"请先在采集窗口打开一条具体视频或图文作品")
        from backend.public_comments import visible_rows
        items=visible_rows(page,20,check_page=require_page)
        if work_url(page.url)!=work:
            raise HTTPException(409,"页面已切换，请重新读取")
        if not items:
            raise HTTPException(422,"未识别到可见评论，请在窗口中完成登录，展开评论并滚动至正文后重试")
        state["items"]=items
    return state

def local(request:Request,user=Depends(require_admin)):
    host=request.headers.get("host","").lower()
    origin=request.headers.get("origin","")
    if (request.client.host not in ("127.0.0.1","::1") or request.url.hostname not in ("localhost","127.0.0.1","::1")
        or origin not in ("http://"+host,"https://"+host)):
        raise HTTPException(403,"仅限本机管理员通过 localhost 或 127.0.0.1 操作")
    return user

def open_conversation(uid,profile,name,draft):
    """Open the official conversation only. Sending stays in the native UI."""
    display.authorize(uid)
    if preview_active():raise blocked("preview_active")
    url="https://www.douyin.com/user/"+profile
    page=display.navigate(uid,url)
    note="未找到可用私信按钮，请在主页核对账号及私信权限。"
    try:
        button=page.get_by_text("私信",exact=True).filter(visible=True)
        button.first.wait_for(state="visible",timeout=5500)
        if (page.url.split("?")[0].rstrip("/")==url and button.count()==1 and
            detect_page(page) not in ("login","verification","network_error")):
            button.click(timeout=3000)
            note="请核对会话对象，再粘贴草稿并在抖音发送。"
            editor=page.locator('[role="dialog"] [contenteditable="true"]:visible, [data-e2e*="im-"] [contenteditable="true"]:visible, [class*="chat"] [contenteditable="true"]:visible')
            editor.first.wait_for(state="visible",timeout=3500)
            if editor.count()==1 and draft and not editor.inner_text().strip() and page.url.split("?")[0].rstrip("/")==url:
                container=editor.locator('xpath=ancestor::*[@role="dialog" or contains(@class,"chat") or contains(@data-e2e,"im-")]')
                if name and any(name in el.inner_text().splitlines() for el in container.all()):
                    editor.fill(draft,timeout=2000)
                    note="草稿已填入，请核对收件人和内容，在抖音点击发送。"
    except Exception:
        pass
    state=state_payload(detect_page(page),preview_active())
    state["conversation"]=note
    return state


class Command(BaseModel):
    lead_id:Optional[int]=Field(None,gt=0)
    text:str=Field("",max_length=2048)
    city_filter:str=Field("",max_length=64)

@router.post("/window/{action}")
async def window(action:str,cmd:Command,user=Depends(local)):
    if action=="conversation":
        if radar.scan_lock.locked():raise HTTPException(409,"正在扫描，请稍后打开私信")
        async with radar.scan_lock:
            with radar.SessionLocal() as db:
                lead=db.get(radar.Lead,cmd.lead_id) if cmd.lead_id else None
                if (not lead or lead.platform!="douyin" or lead.source_type!="public_video"
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",lead.author_id or "")
                    or lead.author_id in radar.GUESTS or lead.author_id=="self" or lead.status!="pending"
                    or ((lead.author_id or "").startswith("dy_") and (lead.source_video_url or "").startswith("https://www.douyin.com/video/745000000000000"))):
                    raise HTTPException(422,"该客户缺少可核对的抖音主页或已被过滤")
                profile,name=lead.author_id,lead.author_name
            if await read_status(user.id)!="closed":
                await check_browser(user.id)
            result=await screen_call(open_conversation,user.id,profile,name,cmd.text.strip())
            if for_owner(user.id):result["desktop"]=True
            return result
    if action not in ("view","open","read","close","status","search"):
        raise HTTPException(404)
    url=target(cmd.text) if action=="open" else ""
    if action=="search":
        query=search_query(keyword(cmd.text),task_city(cmd.city_filter))
        url="https://www.douyin.com/search/"+quote(query,safe="")+"?type=video"
        action="open"
    try:
        if action=="status":
            result=state_payload(await read_status(user.id),preview_active())
        else:
            result=await asyncio.get_running_loop().run_in_executor(worker,run,action,user.id,url)
        if for_owner(user.id):
            result["desktop"]=True
        return result
    except asyncio.TimeoutError:
        return state_payload("busy",preview_active())
    except ActiveTabUnavailable:
        raise HTTPException(409,"请在 Chrome 中选中抖音页面，再重新检查。") from None
    except HTTPException as exc:
        if action in ("view","open") and exc.status_code in (409,502):
            return state_payload("busy" if exc.status_code==409 else "network_error",preview_active())
        raise
    except Exception:
        raise HTTPException(409,"窗口正在跳转或已关闭，请稍后刷新状态")

class Item(BaseModel):
    commented_at:str=Field("",max_length=64)
    author_name:str=Field(min_length=1,max_length=128)
    content:str=Field(min_length=1,max_length=4096)
    author_id:str=Field(pattern=r"^[\w-]{1,128}$")
    source_video_title:str=Field(max_length=256)

class Selection(BaseModel):
    url:str
    items:list[Item]=Field(min_length=1,max_length=20)

@router.post("/import")
async def save(data:Selection,user=Depends(local),db=Depends(get_db)):
    url=work_url(data.url)
    if not url: raise HTTPException(422,"无效作品")
    async with radar.scan_lock:
        count,high=await radar.save_comments(db,radar.get_or_create_store(db),[i.model_dump() for i in data.items],url,"douyin",False)
        db.commit()
        return {"collected":count,"high_intent":high}

def check_memory(group=None):
    """Leave headroom for FastAPI and Chrome before a cgroup OOM kills both."""
    try:
        if group is None:
            if Path("/proc/self/cgroup").read_text().strip()!="0::/system.slice/shenglang.service":
                return
            group=Path("/sys/fs/cgroup/system.slice/shenglang.service")
        maximum=int((group/"memory.max").read_text())
        used=int((group/"memory.current").read_text())
        inactive=int(dict(line.split() for line in (group/"memory.stat").read_text().splitlines()).get("inactive_file",0))
    except (OSError,ValueError):
        return
    if used-inactive>maximum-192*1024**2:
        raise HTTPException(503,"工作台内存接近上限，已停止本轮采集。请关闭多余的浏览器标签页或检查服务内存配置。")


def skip_playback(route):
    """Only for scan tabs. Keep the shared navigation guard and all page controls."""
    req=route.request
    if not req.is_navigation_request() and (req.resource_type=="media" or
            urlsplit(req.url).path.lower().endswith((".mp4",".webm",".m4s",".m3u8"))):
        return route.abort()
    return route.fallback()


def require_page(tab):
    # Work/search tabs often do not show the account menu. Always pause on a
    # visible blocker even if the original administrator page was logged in.
    state=detect_page(tab)
    if state not in ("logged_in","unknown"):
        if state!="closed":
            display.focus(tab)
        raise blocked(state)
    check_memory()


def load_work_page(tab,url):
    check_memory()
    tab.route("**/*",skip_playback)
    try:
        tab.goto(url,wait_until="domcontentloaded",timeout=60000)
    except Exception:
        state=detect_page(tab)
        if state in ("login","verification"):
            display.focus(tab)
            raise blocked(state) from None
        if not tab.is_closed():
            tab.close()
        raise blocked("network_error") from None


class WorkChanged(HTTPException):
    def __init__(self):
        super().__init__(409,"作品页面发生跳转，本次不入库")


def auto_read(uid,url,limit):
    """Read in a separate tab without replacing the administrator preview."""
    from backend.public_comments import visible_rows
    if preview_active():
        raise blocked("preview_active")
    tab=display.scan_tab(uid) if native_chrome() else display.ensure(uid).new_page()
    try:
        load_work_page(tab,target(url))
        tab.wait_for_timeout(2200)
        require_page(tab)
        canonical=work_url(tab.url)
        if not canonical:
            if "/user/" in tab.url:
                raise HTTPException(422,"这是作者主页，请改用具体作品链接")
            raise HTTPException(409,"作品未打开，请检查链接或在采集窗口登录")
        requested=work_url(url)
        if requested and requested.split("/")[-1]!=canonical.split("/")[-1]:
            raise WorkChanged()
        diagnosis={}
        def check_work(page):
            require_page(page)
            if work_url(page.url)!=canonical:
                raise WorkChanged()
        items=visible_rows(tab,limit,check_page=check_work,wait_seconds=90 if limit>=50 else 55,diagnosis=diagnosis)
        if work_url(tab.url)!=canonical:
            raise WorkChanged()
        if not items:
            raise HTTPException(422,diagnosis.get("reason","未读到可见评论"))
        return canonical,items
    except HTTPException as exc:
        if exc.status_code==428:
            if not tab.is_closed():
                tab.unroute("**/*",skip_playback)
            tab=None
        raise
    finally:
        if tab and not tab.is_closed():
            tab.close()


class AutoRequest(BaseModel):
    expand:bool=False
    terms:str=Field("",max_length=4096)
    kind:str=Field("video",pattern="^(video|keyword)$")
    text:str=Field(min_length=1,max_length=2048)
    mode:str=Field(pattern="^(browser|api)$")
    city_filter:str=Field("",max_length=64)
    recent_minutes:Optional[Literal[0,5,15,30,60,180,1440]]=None
    minutes:Optional[Literal[5,10,15,30,60]]=None
    task_id:Optional[int]=Field(None,gt=0)
    enabled:bool=True
    platform:Literal["douyin"]="douyin"


@router.post("/auto")
async def automate(cmd:AutoRequest,user=Depends(local),db=Depends(get_db)):
    url=keyword(cmd.text) if cmd.kind=="keyword" else target(cmd.text)
    if cmd.kind=="video" and not work_url(url) and urlsplit(url).hostname!="v.douyin.com":
        raise HTTPException(422,"请粘贴单条图文或视频的分享链接，不能使用作者主页")
    async with radar.scan_lock:
        store=radar.get_or_create_store(db)
        if cmd.mode=="api" and not (store.douyin_collector_url or radar.settings.DOUYIN_COLLECTOR_URL):
            raise HTTPException(422,"门店尚未配置授权采集服务，请先在门店设置中接入")
        if cmd.task_id:
            task=db.get(MonitorTask,cmd.task_id)
            if not task:
                raise HTTPException(404,"任务已不存在，请刷新列表")
            radar.check_owner(db,task.id,user)
            if task.task_type!=cmd.kind or task.platform!="douyin":
                raise HTTPException(422,"请另建任务以更改平台或监控类型")
            city=task_city(cmd.city_filter,task.city_filter or store.city)
            if cmd.kind=="keyword":city=effective_city(url,city)
            if (task.target_value,task.city_filter)!=(url,city) and find_task(db,cmd.kind,url,city,exclude=task.id):
                raise HTTPException(409,"已存在相同目标的监控任务")
            if task.total_leads and (task.target_value!=url or task.city_filter!=city):
                raise HTTPException(409,"此任务已有线索，请新建任务以保留原目标和城市的统计")
        else:
            city=task_city(cmd.city_filter,store.city)
            if cmd.kind=="keyword":city=effective_city(url,city)
            task=find_task(db,cmd.kind,url,city)
            if task:
                radar.check_owner(db,task.id,user)
                if db.get(radar.AutoSource,task.id):
                    raise HTTPException(409,"已有相同目标的采集任务，请在任务列表中编辑")
        prior=db.get(radar.FreshWindow,task.id) if task else None
        if cmd.minutes and cmd.recent_minutes is None and prior and 0<prior.minutes<cmd.minutes:
            raise HTTPException(422,"请同时扩大评论时间范围，避免漏掉两轮之间的评论")
        if cmd.mode=="browser" and cmd.enabled:
            await check_browser(user.id)
        if not task:
            task=MonitorTask(platform="douyin",task_type=cmd.kind,target_value=url,city_filter=city)
            db.add(task)
            db.flush()
        elif task.target_value!=url or task.city_filter!=city:
            task.target_value=url
            task.city_filter=city
            db.query(radar.RecentBatch).filter_by(task_id=task.id).delete()
            source=db.get(radar.AutoSource,task.id)
            if source:
                source.resolved=""
        task.is_active=cmd.enabled
        db.merge(radar.CommentRule(task_id=task.id,terms=cmd.terms.strip()))
        db.merge(radar.AutoSource(task_id=task.id,mode=cmd.mode,owner_id=user.id))
        if cmd.recent_minutes is not None:
            if 0<cmd.recent_minutes<(cmd.minutes or radar.scan_interval(db,task.id).total_seconds()/60):
                raise HTTPException(422,"评论时间范围不能短于检查间隔")
            db.merge(radar.FreshWindow(task_id=task.id,minutes=cmd.recent_minutes))
        if cmd.minutes is not None:
            db.merge(radar.SchedulePolicy(task_id=task.id,minutes=cmd.minutes))
        option=db.get(radar.WatchPolicy,task.id) or radar.WatchPolicy(task_id=task.id,cursor=0)
        option.expand=cmd.expand and cmd.mode=="browser" and cmd.kind=="keyword"
        db.add(option)
        radar.set_watch(db,task.id,cmd.enabled)
        db.commit()
        return {"id":task.id,"mode":cmd.mode,"auto":cmd.enabled,"city_filter":city,
                "search_query":search_query(url,city) if cmd.kind=="keyword" else ""}

def search_results(uid,query):
    if preview_active():
        raise blocked("preview_active")
    tab=display.scan_tab(uid) if native_chrome() else display.ensure(uid).new_page()
    try:
        load_work_page(tab,"https://www.douyin.com/search/"+quote(query,safe="")+"?type=video")
        return wait_for_results(tab,require_page)
    except HTTPException as exc:
        if exc.status_code==428:
            if not tab.is_closed():
                tab.unroute("**/*",skip_playback)
            tab=None
        raise
    finally:
        if tab and not tab.is_closed():
            tab.close()


@router.post("/tasks/{task_id}/check-search")
async def check_search(task_id:int,user=Depends(local),db=Depends(get_db)):
    """Use the task's own search path without opening works or writing a scan."""
    if radar.scan_lock.locked():
        raise blocked("busy")
    async with radar.scan_lock:
        task=db.get(MonitorTask,task_id)
        source=db.get(radar.AutoSource,task_id)
        if not task or not source:
            raise HTTPException(404,"未找到浏览器任务")
        radar.check_owner(db,task_id,user)
        if task.platform!="douyin" or task.task_type!="keyword" or source.mode!="browser":
            raise HTTPException(422,"仅支持抖音浏览器关键词任务")
        query=search_query(task.target_value,task.city_filter or db.query(StoreProfile.city).limit(1).scalar() or "")
        await check_browser(user.id)
        result=await screen_call(search_results,user.id,query)
        return {"task_id":task_id,"query":query,**result.summary()}


def search_comments(uid,keyword,limit,visited,progress=None):
    from collections import Counter
    result=search_results(uid,keyword)
    if not result.links:
        raise HTTPException(422, SEARCH_MESSAGES[result.reason])
    links=result.links
    from backend.operations import prioritize
    recent=getattr(result,"recent",())
    selected=prioritize(links,recent,visited)
    if hasattr(visited,"__dict__"):
        visited.search_summary=("已点最新发布" if getattr(result,"sorted_latest",False) else "按可见日期排序")+f" · 候选 {len(links)} 部，有日期 {getattr(result,'dated',0)} 部，近三天选中 {sum(u in recent for u in selected)} 部"
    groups=[]
    errors=Counter()
    for index,url in enumerate(selected,1):
        if progress:
            progress(f"搜索找到 {len(links)} 部作品，正在读取第 {index}/{len(selected)} 部的评论，已读 {sum(map(len,groups))} 条")
        try:
            source,rows=auto_read(uid,url,max(20,limit))
            for item in rows:
                item["source_video_url"]=source
            groups.append(sorted(rows,key=lambda x:x.get("commented_at",""),reverse=True))
        except WorkChanged:
            errors["跳转作品已跳过"]+=1
        except HTTPException as exc:
            if exc.status_code in (409,428,503):
                raise
            errors[exc.detail if exc.status_code==422 else "打开作品失败"]+=1
        except Exception:
            errors["读取页面失败"]+=1
    # Round-robin so the first work cannot consume the entire budget.
    return selected,[g[i] for i in range(max(20,limit)) for g in groups if i<len(g)],errors


async def screen_call(fn,*args):
    try:
        return await asyncio.get_running_loop().run_in_executor(worker,fn,*args)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(409,"画面正在切换，请刷新")


@router.post("/screen")
async def screen(user=Depends(local)):
    frame,data=await screen_call(display.capture,user.id)
    return Response(data,media_type="image/jpeg",headers={"Cache-Control":"no-store, private","X-Frame-Id":frame,"X-Content-Type-Options":"nosniff"})


@router.post("/gesture")
async def gesture(cmd:Gesture,user=Depends(local)):
    return await screen_call(display.interact,user.id,cmd)
