import os
"""Read visible public comments only. No persistent account or browser storage."""
import re
import time
from urllib.parse import urlsplit

def video_url(text):
    match = re.search(r"https://(?:(?:www\.|m\.)?douyin\.com/(?:share/)?(?:video|note)/\d+|v\.douyin\.com/[a-zA-Z0-9_-]+/?)", text.replace(chr(92)+":",":"))
    return match.group(0) if match else ""

def read_public_comments(target, limit):
    from playwright.sync_api import sync_playwright
    url = video_url(target)
    if not url:
        raise ValueError("请填写抖音视频链接")
    hosts = ("douyin.com","douyincdn.com","douyinpic.com","byteimg.com","bytedance.com","bytednsdoc.com","bytegoofy.com","bytedance.net","douyinstatic.com","snssdk.com","pstatp.com","bytegecko.com","bytescm.com","ibytedtos.com")
    def guard(route):
        req = route.request
        parts = urlsplit(req.url)
        allowed = hosts[:1]+("iesdouyin.com",) if req.is_navigation_request() else hosts
        if (parts.scheme == "https" and parts.port in (443,None)
                and any(parts.hostname == h or (parts.hostname or "").endswith("."+h) for h in allowed)
                and req.resource_type not in ("media","font","image")):
            return route.continue_()
        return route.abort()
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True,**({"executable_path":os.environ["COLLECTOR_CHROME"]} if os.getenv("COLLECTOR_CHROME") else {"channel":"chrome"}))
        except Exception:
            raise RuntimeError("未找到可用的 Chrome，请配置授权采集服务或手动导入")
        try:
            page=browser.new_page(locale="zh-CN",service_workers="block")
            page.route("**/*",guard)
            page.goto(url,wait_until="domcontentloaded",timeout=25000)
            return visible_rows(page,limit)
        finally:
            browser.close()

def visible_rows(page,limit,*,check_page=None,wait_seconds=10,diagnosis=None):
    """Wait for a late panel, then scroll within the existing read budget."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    rows=page.locator('[data-e2e="comment-item"]:visible')
    heading=page.get_by_text(re.compile(r"^全部评论(?:\s*[(（]?\d+[)）]?)?$")).first
    toggle=page.locator('[data-e2e="feed-comment-icon"]:visible,[data-e2e="video-comment"]:visible,[data-e2e="comment-icon"]:visible').first
    tab=page.get_by_text(re.compile(r"^评论\s*[(（]\d+[)）]$")).first
    notices=page.locator('body :is(span,p,div,h3):visible:not([data-e2e="comment-item"] *):not([data-e2e="comment-item"])')
    empty=notices.and_(page.get_by_text(re.compile(r"^(?:暂无评论|还没有评论|暂无评论，抢沙发|作者已关闭评论|评论已关闭|暂时没有更多评论)[。！!]?$"))).first
    items={}
    deadline=time.monotonic()+wait_seconds
    opened=scrolled=False
    sorted_once=False
    empty_since=None
    stale=rounds=0
    reason="评论区未加载"
    while True:
        if check_page:
            check_page(page)
        if not sorted_once and rows.count():
            sorted_once=True
            # Only the official comment toolbar, never a comment, caption or global search control.
            sort=page.locator('[data-e2e="comment-sort"] :is(button,[role="tab"],[role="option"]):visible,[data-e2e="comment-header"] :is(button,[role="tab"]):visible').filter(has_text=re.compile(r"^\s*(最新|按时间排序|最新发布)\s*$"))
            if sort.count()==1 and sort.get_attribute("aria-selected")!="true":
                try:
                    sort.click(timeout=1200)
                    page.wait_for_timeout(650)
                    continue
                except PlaywrightTimeout:
                    pass
        before=len(items)
        for item in parse_rows(rows,page.title()[:256],limit):
            items[item["author_id"],item["content"]]=item
        if items:
            stale=stale+1 if len(items)==before else 0
            rounds+=1
            if (len(items)>=limit and rounds>=2) or stale>=2 or rounds>=(18 if limit>=50 else 8) or empty.is_visible():
                break
            last=rows.last if rows.count() else heading
            if last.is_visible():
                try:
                    # A wheel event over a finished list can advance the video feed.
                    moved=last.evaluate("""el=>{
                        for(let p=el.parentElement;p && p!==document.body && p!==document.documentElement;p=p.parentElement){
                            if(!/^(auto|scroll|overlay)$/.test(getComputedStyle(p).overflowY))continue;
                            if(p.scrollHeight<=p.clientHeight)continue;
                            if(p.querySelector("video"))return false;
                            const before=p.scrollTop;
                            p.scrollTop+=Math.min(520,p.clientHeight);
                            return p.scrollTop>before;
                        }
                        return false;
                    }""",timeout=1800)
                    if not moved and rounds>=2:break
                except PlaywrightTimeout:
                    pass
        else:
            now=time.monotonic()
            if empty.is_visible():
                empty_since=empty_since or now
                if now-empty_since>=1.5:
                    reason="页面提示暂无评论或已关闭"
                    break
            else:
                empty_since=None
            if now>=deadline:
                break
            if rows.count():
                reason="已显示评论但未识别到正文"
            elif heading.is_visible():
                reason="评论列表未加载"
                if not scrolled:
                    try:
                        heading.scroll_into_view_if_needed(timeout=1800)
                        scrolled=True
                    except PlaywrightTimeout:
                        pass
            elif not opened and empty_since is None:
                trigger=tab if tab.is_visible() else toggle
                if trigger.is_visible():
                    opened=True
                    reason="评论入口未响应"
                    try:
                        trigger.click(timeout=2500)
                        reason="展开后未显示评论"
                    except PlaywrightTimeout:
                        pass
        page.wait_for_timeout(550 if items else 950)
    if check_page:
        check_page(page)
    if diagnosis is not None and not items:
        diagnosis["reason"]=reason
    return newest(items,limit)


def newest(items,limit):
    return sorted(items.values(),key=lambda row:row.get("commented_at") or "",reverse=True)[:limit]


def parse_rows(rows,title,limit):
    from backend.comment_time import comment_time
    items={}
    batch=rows.evaluate_all(r"""nodes=>{
      const visible=e=>e&&e.getClientRects().length&&!e.closest('[hidden],[aria-hidden="true"]')&&
        (e.checkVisibility?e.checkVisibility({opacityProperty:true,visibilityProperty:true}):getComputedStyle(e).visibility!=='hidden');
      const author=a=>visible(a)&&a.innerText.trim()&&a.protocol==='https:'&&/^(www\.|m\.)?douyin\.com$/.test(a.hostname);
      const stamp=/^(刚刚|\d{1,4}(秒|分钟|小时|天|周|个月|月|年)前|[今昨]天\s*\d{1,2}:\d{2}|(?:\d{4}[-年])?\d{1,2}[-月]\d{1,2}日?(?:\s+\d{1,2}:\d{2})?)(?:\s*[·•].*)?$/;
      const links=[...document.querySelectorAll('a[href*="/user/"]')].filter(author);
      const out=[];
      for(const a of links){
        const name=a.innerText.trim(),path=a.pathname;
        let box=a.parentElement;
        for(let depth=0;box&&depth<10&&box!==document.body;depth++,box=box.parentElement){
          const lines=box.innerText.split(/\n/).map(s=>s.trim()).filter(Boolean);
          if(lines.length>180)break;
          const start=lines.findIndex(x=>x===name||x.startsWith(name+' '));
          if(start<0)continue;
          const idx=lines.findIndex((s,i)=>i>start&&stamp.test(s));
          if(idx<0)continue;
          if(!box.closest('[data-e2e="comment-item"]')&&!lines.slice(idx+1).some(s=>s==='回复'))continue;
          if(!box.closest('[data-e2e="comment-item"]')&&box.querySelector('[data-e2e="comment-item"]'))break;
          if([...box.querySelectorAll('a[href*="/user/"]')].some(b=>b!==a&&visible(b)&&b.innerText.trim()&&b.compareDocumentPosition(a)&4))break;
          const body=lines.slice(start+1,idx).filter(s=>!['作者','...','…','置顶','互关','朋友','粉丝','关注','已关注'].includes(s)).join('\n');
          if(body)out.push([name,path,body,lines[idx]]);
          break;
        }
      }
      for(const row of nodes){
        const a=[...row.querySelectorAll('a[href*="/user/"]')].find(author);
        const body=row.querySelector('[data-e2e="comment-level-1"],[data-e2e="comment-content"],[data-e2e="comment-text"]');
        if(!a||!visible(body)||body.contains(a))continue;
        const label=row.innerText.split('\n').find(s=>stamp.test(s.trim()))||"";
        if(!out.some(x=>x[1]===a.pathname&&x[3]===label))out.push([a.innerText.trim(),a.pathname,body.innerText.trim(),label]);
      }
      return out;
    }""")
    for name,path,body,stamp in batch:
        match=re.fullmatch(r"/user/([\w-]{1,128})/?",path)
        if not (match and name and body):
            continue
        uid=match.group(1)
        label=re.split('[·•]',stamp)[0].strip()
        published=comment_time(label)
        items[uid,body]=dict(author_name=name[:128],author_id=uid,content=body[:4096],source_video_title=title,
            time_label=label,commented_at=published.isoformat()+"Z" if published else "")
    return newest(items,limit)
