"""Local administrator controls for the embedded Chrome collector."""
import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Literal, Optional
from urllib.parse import urlsplit,parse_qs
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,Field
from backend.auth import require_admin
from backend.browser_status import blocked, detect_page, state_payload
from backend.desktop import for_owner
from backend.database import get_db
from backend.models import MonitorTask
from backend.task_config import find_task, keyword, search_query, task_city
from backend.routers import radar_leads_router as radar

router=APIRouter(prefix="/api/collector")
worker=ThreadPoolExecutor(max_workers=1)
STATE_TIMEOUT=5.0
SELF_PAGE="https://www.douyin.com/user/self"
from backend.embedded import ActiveTabUnavailable, display,Gesture
from fastapi import Response
hostnames={"douyin.com","www.douyin.com","m.douyin.com","v.douyin.com","www.iesdouyin.com","iesdouyin.com"}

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

def work_url(raw):
    u=urlsplit(raw)
    if u.scheme!="https" or u.netloc not in hostnames:
        return ""
    modal=parse_qs(u.query).get("modal_id",[""])[0]
    if modal.isdigit():
        return "https://www.douyin.com/video/"+modal
    m=re.fullmatch(r"/(?:(?:jingxuan|share)/)?(video|note)/(\d+)/?",u.path)
    return "https://www.douyin.com/"+m[1]+"/"+m[2] if m else ""

def shutdown():
    display.stop()


def _drive_desktop():
    # Route handlers need the sync Playwright event loop even when the
    # workbench tab is hidden and the operator is in the desktop viewer.
    if display.desktop is None or display.owner is None:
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
        if display.desktop is None:
            await asyncio.sleep(.25)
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
        return detect_page(display.current(uid,active=True))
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
    state=state_payload(detect_page(page),preview_active())
    state.update(url=work,title=page.title()[:120] if work else "")
    if action=="read":
        if not state["ready"]:
            raise blocked(state["login_state"])
        if not work:
            raise HTTPException(422,"请先在采集窗口打开一条具体视频或图文作品")
        from backend.public_comments import visible_rows
        items=visible_rows(page,20)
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

class Command(BaseModel):
    text:str=Field("",max_length=2048)
    city_filter:str=Field("",max_length=64)

@router.post("/window/{action}")
async def window(action:str,cmd:Command,user=Depends(local)):
    if action not in ("view","open","read","close","status","search"):
        raise HTTPException(404)
    url=target(cmd.text) if action=="open" else ""
    if action=="search":
        from urllib.parse import quote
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

def require_page(tab):
    # Work/search tabs often do not show the account menu. Always pause on a
    # visible blocker even if the original administrator page was logged in.
    state=detect_page(tab)
    if state not in ("logged_in","unknown"):
        if state!="closed":
            display.focus(tab)
        raise blocked(state)


def load_work_page(tab,url):
    try:
        tab.goto(url,wait_until="domcontentloaded",timeout=30000)
    except Exception:
        state=detect_page(tab)
        if state in ("login","verification"):
            display.focus(tab)
            raise blocked(state) from None
        if not tab.is_closed():
            tab.close()
        raise blocked("network_error") from None


def auto_read(uid,url,limit):
    """Read in a separate tab without replacing the administrator preview."""
    from backend.public_comments import visible_rows
    if preview_active():
        raise blocked("preview_active")
    ctx=display.ensure(uid)
    tab=ctx.new_page()
    try:
        load_work_page(tab,target(url))
        tab.wait_for_timeout(2200)
        require_page(tab)
        canonical=work_url(tab.url)
        if not canonical:
            if "/user/" in tab.url:
                raise HTTPException(422,"这是作者主页，请改用具体作品链接")
            raise HTTPException(409,"作品未打开，请检查链接或在采集窗口登录")
        items=visible_rows(tab,limit)
        require_page(tab)
        if work_url(tab.url)!=canonical:
            raise HTTPException(409,"作品页面发生跳转，本次不入库")
        if not items:
            raise HTTPException(422,"未读到评论，请确认登录、评论可见性和作品链接")
        return canonical,items
    except HTTPException as exc:
        if exc.status_code==428:
            tab=None
        raise
    finally:
        if tab and not tab.is_closed():
            tab.close()


class AutoRequest(BaseModel):
    terms:str=Field("",max_length=300)
    kind:str=Field("video",pattern="^(video|keyword)$")
    text:str=Field(min_length=1,max_length=2048)
    mode:str=Field(pattern="^(browser|api)$")
    city_filter:str=Field("",max_length=64)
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
            if find_task(db,cmd.kind,url,city,exclude=task.id):
                raise HTTPException(409,"已存在相同目标的监控任务")
            if task.total_leads and (task.target_value!=url or task.city_filter!=city):
                raise HTTPException(409,"此任务已有线索，请新建任务以保留原目标和城市的统计")
        else:
            city=task_city(cmd.city_filter,store.city)
            task=find_task(db,cmd.kind,url,city)
            if task:
                radar.check_owner(db,task.id,user)
                if db.get(radar.AutoSource,task.id):
                    raise HTTPException(409,"已有相同目标的采集任务，请在任务列表中编辑")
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
        if cmd.minutes is not None:
            db.merge(radar.SchedulePolicy(task_id=task.id,minutes=cmd.minutes))
        radar.set_watch(db,task.id,cmd.enabled)
        db.commit()
        return {"id":task.id,"mode":cmd.mode,"auto":cmd.enabled,"city_filter":city,
                "search_query":search_query(url,city) if cmd.kind=="keyword" else ""}

def search_comments(uid,keyword,limit,visited):
    from urllib.parse import quote
    if preview_active():
        raise blocked("preview_active")
    ctx=display.ensure(uid)
    tab=ctx.new_page()
    links={}
    try:
        load_work_page(tab,"https://www.douyin.com/search/"+quote(keyword,safe="")+"?type=video")
        for attempt in range(15):
            tab.wait_for_timeout(1000)
            require_page(tab)
            for href in tab.locator('a[href*="/video/"]:visible,a[href*="/note/"]:visible,a[href*="modal_id="]:visible').evaluate_all("nodes=>nodes.map(n=>n.href)"):
                url=work_url(href)
                if url:
                    links[url]=True
            if len(links)>=10:
                break
            if links and attempt>=4:
                break
            if links and attempt==3:
                tab.mouse.wheel(0,760)
        # A notice can appear after the last list read. Retain a blocked tab
        # for the owner and never treat it as an empty result set.
        require_page(tab)
    except HTTPException as exc:
        if exc.status_code==428:
            tab=None
        raise
    finally:
        if tab and not tab.is_closed():
            tab.close()
    if not links:
        raise HTTPException(422,"搜索页未显示可读取的作品链接。请检查实际搜索词和页面加载情况，本次未读取评论。")
    selected=sorted(links,key=lambda x:visited.get(x,""))[:3]
    groups=[]
    errors=0
    for url in selected:
        try:
            source,rows=auto_read(uid,url,limit)
            for item in rows:
                item["source_video_url"]=source
            groups.append(sorted(rows,key=lambda x:x.get("commented_at",""),reverse=True))
        except HTTPException as exc:
            if exc.status_code in (409,428):
                raise
            errors+=1
        except Exception:
            errors+=1
    # Round-robin so the first work cannot consume the entire budget.
    return selected,[g[i] for i in range(limit) for g in groups if i<len(g)],errors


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
