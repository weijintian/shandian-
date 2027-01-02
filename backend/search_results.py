"""Read public work links and coarse loading indicators on the visible search page."""
from dataclasses import dataclass
import re
import time
from urllib.parse import parse_qs, urlsplit

SEARCH_WAIT_SECONDS = 60
HOSTS = {"douyin.com", "www.douyin.com", "m.douyin.com", "v.douyin.com",
         "www.iesdouyin.com", "iesdouyin.com"}


def work_url(raw):
    try:
        u = urlsplit(raw)
    except ValueError:
        return ""
    if u.scheme != "https" or u.netloc not in HOSTS:
        return ""
    modal = parse_qs(u.query).get("modal_id", [""])[0]
    if re.fullmatch(r"[0-9]+", modal):
        return "https://www.douyin.com/video/" + modal
    m = re.fullmatch(r"/(?:(?:jingxuan|share)/)?(video|note)/([0-9]+)/?", u.path)
    return "https://www.douyin.com/" + m[1] + "/" + m[2] if m else ""


# No page text, account details, thumbnails, or author links leave the page.
# A link with display:contents may have a visible child but no box of its own.
_SNAPSHOT = r"""
() => {
  const visible = el => {
    if (el.closest('[hidden],[aria-hidden="true"],nav,header,aside,[role="navigation"]')) return false;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) return false;
    const box=el.getBoundingClientRect();
    return box.width>0 && box.height>0 && box.top<innerHeight && box.bottom>0
      && box.left<innerWidth && box.right>0;
  };
  const shown = el => visible(el) || (getComputedStyle(el).display==="contents"
      && [...el.children].some(visible));
  const links = new Set(), age = new Map(), dates = [];
  for (const a of document.querySelectorAll('a[href],[role="link"][href]')) {
    const raw=a.getAttribute("href");
    if (!raw || !/\/(?:video|note)\/|[?&]modal_id=/.test(raw) || !shown(a)) continue;
    let u;
    try { u = new URL(raw,document.baseURI); } catch { continue; }
    if (u.protocol!=="https:" || u.username || u.password || u.port) continue;
    const id = u.searchParams.get("modal_id");
    const url=u.origin+u.pathname+(id && /^[0-9]+$/.test(id)?"?modal_id="+id:"");
    links.add(url);
    const card=a.closest('[data-e2e*="search-card-video"],[data-e2e="search-result-item"],li,article')||a;
    for(const el of card.querySelectorAll('time,span,div,[data-e2e*="time"]')){
      if(!visible(el)||el.closest('[data-e2e*="desc"],[data-e2e*="comment"]'))continue;
      if(el.childElementCount>1)continue;
      const m=(el.innerText||"").trim().match(/^[·•]?\s*(?:发布于\s*)?(刚刚|(\d{1,4})(秒|分钟|小时|天|周|个月|月|年)前|[今昨]天(?:\s*\d{1,2}:\d{2})?|(?:\d{4}[-年])?\d{1,2}[-月]\d{1,2}日?(?:\s+\d{1,2}:\d{2})?)$/);
      if(m){
        dates.push([url,m[1]]);
        if(m[1]==="刚刚"||["秒","分钟","小时"].includes(m[3]))age.set(url,m[1]==="刚刚"?0:Number(m[2])*({"秒":1,"分钟":60,"小时":3600})[m[3]]);
        break;
      }
    }
  }
  const any = selector => [...document.querySelectorAll(selector)].some(visible);
  const cards = any('[data-e2e*="search-card-video"],[data-e2e="search-result-item"],main video,[role="main"] video');
  let empty=false, loading=document.readyState==="loading" || any('[aria-busy="true"],[role="progressbar"],[class*="skeleton" i]');
  if (!links.size) {
    for (const el of document.querySelectorAll('div,span,p,h2,h3,[role="status"]')) {
      if (el.childElementCount || el.closest('article,[data-e2e*="comment"],[data-e2e*="desc"]')) continue;
      const label=(el.textContent||"").trim().replace(/\s/g,"");
      if (/^(?:暂无(?:相关)?(?:搜索)?(?:结果|视频|作品|内容)|没有找到(?:相关)?(?:结果|作品|内容|视频)|未找到相关(?:内容|结果|视频)|没有搜索结果)[。！!]?$/.test(label) && visible(el)) empty=true;
      if (/^(?:正在)?加载中[.…]*$/.test(label) && visible(el)) loading=true;
      if (/^\d{1,2}:\d{2}(?::\d{2})?$/.test(label) && visible(el)) return {links:[],cards:true,empty:false,loading};
    }
  }
  return {dates,links:[...links].sort((a,b)=>(age.get(a)??Infinity)-(age.get(b)??Infinity)),cards,empty,loading};
}
"""


@dataclass(frozen=True)
class SearchResult:
    links: tuple[str, ...]
    elapsed: float
    reason: str
    recent: tuple[str,...]=()
    dated: int=0
    sorted_latest: bool=False

    def summary(self):
        return {"count": len(self.links), "seconds": self.elapsed, "reason": self.reason,
                "message": SEARCH_MESSAGES.get(self.reason, "")}


SEARCH_MESSAGES = {
    "empty": "抖音搜索页明确提示没有相关结果。请核对城市和关键词，本次未读取评论。",
    "no_links": "搜索页显示了作品卡片，但未找到可用的作品链接。可复制作品分享链接，改用「指定作品」。本次未读取评论。",
    "loading": "等待 60 秒后搜索页仍在加载。请检查页面和网络状况，本次未读取评论。",
    "unknown": "未能确认搜索结果，页面也没有提示无结果。请查看抖音窗口是否有弹窗或网络提示，本次未读取评论。",
    "redirect": "浏览器离开了抖音搜索页。请检查抖音窗口，本次未读取评论。",
}


def rank_visible(links,dates,now):
    from backend.comment_time import comment_time
    from datetime import timedelta,datetime
    known={}
    for raw,label in dates:
        key=work_url(raw)
        if key not in links:continue
        if label in ("今天","昨天"):label+=" 00:00"
        stamp=comment_time(label,now)
        if stamp:known[key]=stamp
    ordered=sorted(links,key=lambda k:known.get(k,datetime.min),reverse=True)
    recent=tuple(k for k in ordered if k in known and known[k]>=now-timedelta(days=3))
    # Keep undated cards in the pool ahead of confirmed old works.
    return tuple([*recent,*[k for k in ordered if k not in known],*[k for k in ordered if k in known and k not in recent]]),recent,len(known)


def select_latest(tab,check_page):
    # Only use the labeled search filter and its visible sort group.
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    try:
        button=tab.get_by_text("筛选",exact=True).and_(tab.locator(":visible"))
        if button.count()!=1:return False
        if button.evaluate("""e=>!!e.closest('article,li,[data-e2e*="comment"],[data-e2e*="search-card"]')"""):return False
        button.hover(timeout=1200)
        tab.wait_for_timeout(350)
        group=tab.locator("div:visible,section:visible").filter(has=tab.get_by_text("综合排序",exact=True)).filter(has=tab.get_by_text("最新发布",exact=True))
        if not group.count():
            button.click(timeout=1000)
            tab.wait_for_timeout(400)
        check_page(tab)
        if not group.count():return False
        block=group.last
        if not block.evaluate("""e=>e.innerText.length<450 && !e.querySelector('video,article') && !e.closest('article,[data-e2e*="comment"]')"""):return False
        option=block.get_by_text("最新发布",exact=True)
        if option.count()!=1:return False
        option.click(timeout=1500)
        tab.wait_for_timeout(950)
        check_page(tab)
        return True
    except PlaywrightTimeout:
        return False


def wait_for_results(tab, check_page):
    """Wait for useful results, not a fixed number of seconds after navigation."""
    start = time.monotonic()
    deadline = start + SEARCH_WAIT_SECONDS
    empty_since = None
    reason = "unknown"
    links = ()
    previous = ()
    from datetime import datetime
    collected={}
    dates=[]
    recent=()
    dated=0
    advanced=False
    attempted=latest=False
    while True:
        check_page(tab)
        url = urlsplit(tab.url)
        if url.scheme != "https" or url.netloc not in HOSTS or not url.path.startswith("/search/"):
            reason = "redirect"
            links = ()
            break
        snapshot = tab.evaluate(_SNAPSHOT)
        links = tuple(dict.fromkeys(link for raw in snapshot["links"] if (link := work_url(raw))))
        now = time.monotonic()
        if links:
            reason = "ready"
            if not attempted:
                attempted=True
                latest=select_latest(tab,check_page) if hasattr(tab,"get_by_text") else False
                if latest:continue
            collected.update(dict.fromkeys(links))
            dates.extend(snapshot.get("dates",[]))
            ranked,recent,dated=rank_visible(collected,dates,datetime.utcnow())
            if len(recent)>=3 or advanced or (links==previous and len(collected)>=3):
                if not advanced and len(recent)<3:
                    advanced=True
                    tab.mouse.wheel(0,640)
                    tab.wait_for_timeout(650)
                    continue
                links=ranked
                break
            if links==previous:links=ranked;break
        elif advanced and collected:
            break
        elif snapshot["cards"]:
            reason = "no_links"
        elif snapshot["loading"]:
            reason = "loading"
        elif snapshot["empty"]:
            reason = "empty"
            if empty_since is not None and now - empty_since >= 2:
                break
        else:
            reason = "unknown"
        if reason != "empty":
            empty_since = None
        elif empty_since is None:
            empty_since = now
        if now >= deadline:
            break
        previous = links
        tab.wait_for_timeout(min(1200, max(1, int((deadline - now) * 1000))))
    # A late verification dialog takes precedence over any links already seen.
    check_page(tab)
    if collected and reason!="redirect":
        links, recent, dated=rank_visible(collected,dates,datetime.utcnow())
        reason="ready"
    return SearchResult(links, round(time.monotonic() - start, 1), reason,recent,dated,latest)
