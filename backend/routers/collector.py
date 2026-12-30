"""Local administrator controls for the embedded Chrome collector."""
import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit,parse_qs
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,Field
from backend.auth import require_admin
from backend.database import get_db
from backend.routers import radar_leads_router as radar
from backend.public_comments import parse_rows

router=APIRouter(prefix="/api/collector")
worker=ThreadPoolExecutor(max_workers=1)
from backend.embedded import display,Gesture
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


def run(action,uid,url):
    display.authorize(uid)
    if action=="view":
        current=display.current(uid)
        if not current or current.url=="about:blank":
            display.navigate(uid,"https://www.douyin.com/")
    if action=="close":
        shutdown()
    if action=="open":
        display.navigate(uid,url)
    page=display.current(uid)
    if not page:
        return {"open":False}
    work=work_url(page.url)
    state={"open":True,"url":work,"title":page.title()[:120] if work else ""}
    try: state["hint"]=page_block(page)
    except Exception: state["hint"]="页面加载中，请稍后刷新"
    if action=="read":
        if not work:
            raise HTTPException(422,"请先在采集窗口打开一条具体视频或图文作品")
        rows=page.locator('[data-e2e="comment-item"]:visible')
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

@router.post("/window/{action}")
async def window(action:str,cmd:Command,user=Depends(local)):
    if action not in ("view","open","read","close","status","search"):
        raise HTTPException(404)
    url=target(cmd.text) if action=="open" else ""
    if action=="search":
        from urllib.parse import quote
        if not 1<=len(cmd.text.strip())<=80:
            raise HTTPException(422,"请输入搜索词")
        url="https://www.douyin.com/search/"+quote(cmd.text.strip(),safe="")+"?type=video"
        action="open"
    try:
        return await asyncio.get_running_loop().run_in_executor(worker,run,action,user.id,url)
    except HTTPException: raise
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

def page_block(tab):
    if "验证" in tab.title() or tab.get_by_text(re.compile("请完成下列验证|拖动滑块|安全验证|完成验证后")).first.is_visible():
        return "抖音要求验证，已暂停。请在内置浏览器 完成验证后恢复任务"
    if tab.get_by_text(re.compile("扫码登录|请先登录|登录后查看|登录后查看更多评论|登录其他账号")).first.is_visible():
        return "需要登录，已暂停。请在内置浏览器 扫码后恢复任务"
    return ""


def require_page(tab):
    reason=page_block(tab)
    if reason:
        display.focus(tab)
        raise HTTPException(428,reason)


def auto_read(uid,url,limit):
    """Read in a separate tab without replacing the administrator preview."""
    from backend.public_comments import visible_rows
    ctx=display.ensure(uid)
    tab=ctx.new_page()
    try:
        tab.goto(target(url),wait_until="domcontentloaded",timeout=30000)
        tab.wait_for_timeout(2200)
        require_page(tab)
        canonical=work_url(tab.url)
        if not canonical:
            if "/user/" in tab.url:
                raise HTTPException(422,"这是作者主页，请改用具体作品链接")
            raise HTTPException(409,"作品未打开，请检查链接或在采集窗口登录")
        if tab.get_by_text(re.compile("扫码登录|请先登录|完成验证|安全验证|登录后查看评论")).first.is_visible():
            raise HTTPException(409,"请在内置浏览器完成登录或验证，再点击立即扫描")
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


@router.post("/auto")
async def automate(cmd:AutoRequest,user=Depends(local),db=Depends(get_db)):
    from datetime import datetime
    from backend.models import MonitorTask
    url=cmd.text.strip() if cmd.kind=="keyword" else target(cmd.text)
    if cmd.kind=="keyword" and (not url or len(url)>80 or "://" in url):
        raise HTTPException(422,"请输入 1 到 80 字的关键词，例如天津 KTV")
    if cmd.kind=="video" and not work_url(url) and urlsplit(url).hostname!="v.douyin.com":
        raise HTTPException(422,"请粘贴单条图文或视频的分享链接，不能使用作者主页")
    store=radar.get_or_create_store(db)
    if cmd.mode=="api" and not (store.douyin_collector_url or radar.settings.DOUYIN_COLLECTOR_URL):
        raise HTTPException(422,"门店尚未配置授权采集服务，请先在门店设置中接入")
    if cmd.mode=="browser":
        state=await window("status",Command(),user)
        if not state["open"]:
            await window("open",Command(text=url if cmd.kind=="video" else ""),user)
    async with radar.scan_lock:
        lookup=db.query(MonitorTask).filter_by(platform="douyin",task_type=cmd.kind)
        if cmd.kind=="keyword":
            from sqlalchemy import func
            task=lookup.filter(func.lower(MonitorTask.target_value)==url.lower()).first()
        else:
            task=lookup.filter_by(target_value=url).first()
        if not task:
            task=MonitorTask(platform="douyin",task_type=cmd.kind,target_value=url,city_filter=store.city,is_active=True)
            db.add(task)
            db.flush()
        config=db.get(radar.AutoSource,task.id)
        if config and config.owner_id!=user.id:
            raise HTTPException(409,"此任务由其他管理员管理")
        db.merge(radar.CommentRule(task_id=task.id,terms=cmd.terms.strip()))
        db.merge(radar.AutoSource(task_id=task.id,mode=cmd.mode,owner_id=user.id))
        db.merge(radar.VideoWatch(task_id=task.id,next_run=datetime.utcnow(),result="等待自动扫描"))
        db.commit()
        return {"id":task.id,"mode":cmd.mode}

def search_comments(uid,keyword,limit,visited):
    from urllib.parse import quote
    ctx=display.ensure(uid)
    tab=ctx.new_page()
    links={}
    try:
        tab.goto("https://www.douyin.com/search/"+quote(keyword,safe="")+"?type=video",
                 wait_until="domcontentloaded",timeout=30000)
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
            if attempt in (3,7,11):
                tab.mouse.wheel(0,760)
    except HTTPException as exc:
        if exc.status_code==428:
            tab=None
        raise
    finally:
        if tab and not tab.is_closed():
            tab.close()
    if not links:
        raise HTTPException(422,"没有识别到可见作品，请检查登录状态、搜索词或页面是否变更")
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
