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
  const links = new Set(), age = new Map();
  for (const a of document.querySelectorAll('a[href],[role="link"][href]')) {
    const raw=a.getAttribute("href");
    if (!raw || !/\/(?:video|note)\/|[?&]modal_id=/.test(raw) || !shown(a)) continue;
    let u;
    try { u = new URL(raw,document.baseURI); } catch { continue; }
    if (u.protocol!=="https:" || u.username || u.password || u.port) continue;
    const id = u.searchParams.get("modal_id");
    const url=u.origin+u.pathname+(id && /^[0-9]+$/.test(id)?"?modal_id="+id:"");
    links.add(url);
    const card=a.closest('[data-e2e*="search-card-video"],[data-e2e="search-result-item"]')||a;
    for(const el of card.querySelectorAll('time,span,[data-e2e*="time"]')){
      if(!visible(el)||el.closest('[data-e2e*="desc"],[data-e2e*="comment"]'))continue;
      const m=(el.innerText||"").trim().match(/^[·•]?\s*(刚刚|(\d{1,3})(秒|分钟|小时)前)$/);
      if(m){
        age.set(url,m[1]==="刚刚"?0:Number(m[2])*({"秒":1,"分钟":60,"小时":3600})[m[3]]);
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
  return {links:[...links].sort((a,b)=>(age.get(a)??Infinity)-(age.get(b)??Infinity)),cards,empty,loading};
}
"""


@dataclass(frozen=True)
class SearchResult:
    links: tuple[str, ...]
    elapsed: float
    reason: str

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


def wait_for_results(tab, check_page):
    """Wait for useful results, not a fixed number of seconds after navigation."""
    start = time.monotonic()
    deadline = start + SEARCH_WAIT_SECONDS
    empty_since = None
    reason = "unknown"
    links = ()
    previous = ()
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
            if len(links) >= 3 or links == previous:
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
    return SearchResult(links, round(time.monotonic() - start, 1), reason)
