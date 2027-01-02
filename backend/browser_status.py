"""Derive collector readiness from visible Douyin page UI only."""

from collections import deque
from urllib.parse import urlsplit

from fastapi import HTTPException

HINTS = {
    "checking": "浏览器仍在加载或执行采集，暂未读到账号状态。请稍后再检查。",
    "closed": "内置浏览器尚未打开。请先打开抖音登录窗口。",
    "login": "尚未登录抖音。请在内置浏览器用抖音 App 扫码登录，再检查状态。",
    "verification": "抖音需要身份验证。请本人在抖音官方页面按提示完成验证，再检查状态。请勿将验证码发给他人。",
    "unknown": "当前页面未显示账号状态。请打开抖音「我的」或展开头像菜单，工作台会重新检查。",
    "network_error": "抖音页面连接异常。请检查服务器网络，重新打开登录窗口。",
    "busy": "内置浏览器正忙或由其他管理员使用，请稍后重试。",
    "preview_active": "登录预览仍在使用。请先关闭预览，再启动任务。",
    "logged_in": "已确认登录抖音，可以启动采集。",
}

# Match whole action labels. “验证码登录” and “发送短信验证码” are ordinary login controls.
_STATUS_LABELS = r"""
  const identity = /^(?:身份验证|接收短信验证码|发送短信验证|请选择身份验证方式|请(?:先|继续)?完成身份验证)$/;
  const identityTitle = /^(?:抖音[-·|]?)?(?:身份验证|请?点击两个形状相同的物体)(?:[-·|]?抖音)?$/;
  const userText = 'article,[data-e2e*="comment-item"],[data-e2e="comment-list"],[role="comment"],.comment,.comment-item,.comment-content,[contenteditable="true"]';
  const fromUser = el => el.closest(userText) || (el.childElementCount && el.querySelector(userText));
  const headings = 'h1,h2,h3,h4,h5,h6,[role="heading"]';
  const isNoticeHeading = el => el.matches(headings) && Array.from(el.childNodes).some(node =>
    node.nodeType === Node.TEXT_NODE && identity.test(node.textContent.replace(/\s/g, "")));
  const clean = text => (text || "").replace(/\s/g, "");
  const login = /^(登录|立即登录|登录抖音|登录[\/或]?注册|注册[\/]?登录|手机号登录|(?:短信)?验证码登录|密码登录|登录其他账号|扫码登录抖音|请登录后继续)$|扫码登录|请先登录|登录后查看|登录后可查看/;
  const offline = /^(无法访问此网站|网络异常|网络连接失败|网络错误|加载失败|网络不给力|未连接到互联网|没有网络连接|ERR_[A-Z_]+|Thissitecan.tbereached|Nointernet)/;
  const poorNetwork = /^(?:检测到)?(?:您的)?网络环境较差(?:[，,]?请更换网络或者?稍后再试)?[。！!]?(?:\[5110\]|【5110】|［5110］)$/;
  const promptState = text => {
    const title = text.match(/^请?点击两个形状相同的物体[。！!]?/);
    if (title && (title[0] === text || poorNetwork.test(text.slice(title[0].length)))) return "verification";
    return poorNetwork.test(text) ? "network_error" : "";
  };
  // Skip layout for leaves and avoid flattening large list containers.
  // Short prompts can be split over several inline elements.
  const labelText = (el, large) => {
    if (!el.childElementCount) return clean(el.textContent);
    if (!large) return clean(el.innerText);
    if (el.childElementCount <= 8 && /形状相同|5110/.test(clean(el.textContent))) return clean(el.innerText);
    let direct = "";
    for (const node of el.childNodes) {
      if (node.nodeType === Node.TEXT_NODE) direct += node.textContent;
    }
    return clean(direct);
  };
  const visible = el => {
    if (el.closest('[hidden],[aria-hidden="true"]')) return false;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) return false;
    const box = el.getBoundingClientRect();
    return box.width>0 && box.height>0 && box.top<innerHeight && box.bottom>0
        && box.left<innerWidth && box.right>0;
  };
  // A prompt can be split across several styled spans. A visible wrapper's
  // innerText can also contain offscreen or transparent child elements.
  const promptFor = (el, text) => {
    if (!el.childElementCount) return promptState(text);
    if (!text.includes("形状相同") && !text.includes("5110")) return "";
    for (const node of el.childNodes) {
      if (node.nodeType !== Node.TEXT_NODE) continue;
      const state = promptState(clean(node.textContent));
      if (state) return state;
    }
    if (!promptState(text)) return "";
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let parts = "";
    while (walker.nextNode()) {
      if (visible(walker.currentNode.parentElement)) parts += walker.currentNode.textContent;
    }
    return promptState(clean(parts));
  };
"""

# Only return an enum. Never return UI text, account details or browser storage.
# Signed-in signals must be actual account controls, not comments, user names,
# or the absence of a login prompt. Negative signals always take precedence.
_VISIBLE_STATE = r"""
() => {
""" + _STATUS_LABELS + r"""
  const challenge = /请完成下列验证|请完成安全验证|请先完成验证|请进行安全验证|请完成以下验证|拖动滑块|滑动滑块|向右滑动完成验证|拖动下方滑块|完成验证后|^安全验证$|^验证中心$/;
  if (!document.body) return "unknown";
  const title = clean(document.title);
  if (title === '验证码中间页' || identityTitle.test(title) || /安全验证|验证中心|抖音验证|人机验证/.test(title)) return "verification";
  let needLogin = false, failed = false, account = false;
  const accountAction = /^(退出登录|退出账号|切换账号|编辑资料|编辑个人资料|编辑个人信息)$/;
  const control = 'button,[role="button"],[role="menuitem"],[role="link"],a[href]';
  const ui = 'header,nav,aside,[role="menu"],[role="navigation"],[role="banner"],[data-e2e*="user-menu"],[data-e2e*="user-info"]';
  // The collapsed profile menu may have no explicit account action. Only
  // the top-level official self page has this alternative set of signals.
  const selfPage = window === window.top && location.origin === "https://www.douyin.com"
      && location.pathname === "/user/self";
  const searchPage = window === window.top && location.origin === "https://www.douyin.com"
      && location.pathname.startsWith("/search/");
  let personalLink=false, unread=false;
  const profileControls = '[role="switch"],[role="tab"],[role="checkbox"],input[type="checkbox"]';
  const prose = 'p,blockquote,pre,code,figcaption,[data-e2e*="desc"],[data-e2e*="comment"],.post-content,.video-desc';
  const section = /^(?:[🔒🔐]\uFE0F?)?(我的预约|稍后再看|观看历史|批量管理)(?:[(（]?\d+(?:\.\d+)?[万亿kKwW]?\+?[)）]?)?(?:[🔒🔐]\uFE0F?)?$/u;
  const profileLabel = text => text === "保存登录信息" ? text : section.exec(text)?.[1];
  const sections = new Set();
  let saveLogin = false;
  const nodes = document.querySelectorAll(headings+','+control+',a,p,span,div,li,label,[role="alert"]'
      +(selfPage ? ','+profileControls : ''));
  for (const el of nodes) {
    const action = el.matches(control) || (selfPage && el.matches(profileControls));
    if (!el.firstChild && !action) continue;
    const large = el.childElementCount > 2 && !action && !el.matches(headings);
    const label = action ? clean(el.getAttribute('aria-label')) : "";
    // Leaf text needs no layout. Filter unrelated elements before checking
    // ancestor selectors and geometry, including on long lists of videos.
    const text = labelText(el, large);
    const short = !large && text.length <= 60 ? text : "";
    const prompt = promptFor(el, text) || promptState(label);
    const verify = prompt === "verification" || identity.test(label) || identity.test(short) || challenge.test(label) || challenge.test(short) || isNoticeHeading(el);
    const error = prompt === "network_error" || offline.test(short);
    const signedOut = login.test(label) || login.test(short);
    const signedIn = accountAction.test(label) || (accountAction.test(short) && (el.closest(ui) || el.closest(control)));
    let personal;
    if (selfPage && !el.matches(headings)) {
      personal = profileLabel(label);
      const name = profileLabel(text);
      if (!personal && name) {
        // A visible wrapper's innerText can include hidden or offscreen
        // descendants. Count a label only on its own visible text element.
        if (!el.childElementCount || Array.from(el.childNodes).some(node =>
          node.nodeType === Node.TEXT_NODE && profileLabel(clean(node.textContent)) === name)) personal = name;
      }
      if (personal && el.closest(prose)) personal = undefined;
    }
    if(searchPage && action && el.closest(ui) && !fromUser(el) && !el.closest(prose)){
      const caption=label || short;
      if(caption==="我的" && el.matches('a[href="/user/self"],a[href^="/user/self?"]') && visible(el))personalLink=true;
      if(/^(消息|私信|通知|朋友)[（(]?[1-9]\d*\+?[）)]?$/.test(caption) && visible(el))unread=true;
    }
    if (!(verify || error || signedOut || signedIn || personal)) continue;
    if (fromUser(el) || !visible(el)) continue;
    if (verify) return "verification";
    if (error) failed = true;
    if (signedOut) needLogin = true;
    if (signedIn) account = true;
    if (personal === "保存登录信息") saveLogin = true;
    else if (personal) sections.add(personal);
  }
  if (failed) return "network_error";
  if (needLogin) return "login";
  if ((searchPage || selfPage) && !account) {
    // Only read navigation labels. Never use the avatar or page title as proof.
    const labels=new Set();
    for(const el of document.querySelectorAll('nav a,aside a,[role="navigation"] a,[data-e2e*="navigation"] a,a[href^="/user/self"],a[href^="/friend"],a[href^="/follow"],[data-e2e*="navigation"] [role="button"]')){
      if(fromUser(el)||el.closest(prose)||!visible(el))continue;
      const label=clean(el.innerText);
      if(/^我的$/.test(label)&&el.pathname==="/user/self"&&el.origin===location.origin)labels.add("self");
      if(/^(朋友|关注)[1-9]\d*\+?$/.test(label)&&el.origin===location.origin&&/^\/(friend|follow)/.test(el.pathname))labels.add(label.slice(0,2));
    }
    if(labels.has("self")&&labels.has("朋友")&&labels.has("关注"))account=true;
  }
  return account || (personalLink && unread) || (saveLogin && sections.size >= 2) ? "logged_in" : "unknown";
}
"""


_VISIBLE_FRAME = """
el => {
""" + _STATUS_LABELS + """
  return !fromUser(el) && visible(el);
}
"""


def visible_page_state(page):
    """Only the host page can confirm login. A visible embedded notice may block it."""
    result = page.evaluate(_VISIBLE_STATE)
    if result == "verification":
        return result
    # Visit only descendants whose full chain of parent frames is visible.
    # Bound the number of browser calls and do not approve an incomplete check.
    pending = deque([(page, 0)])
    remaining, inspected = 16, 0
    incomplete = False
    while pending:
        parent, depth = pending.popleft()
        try:
            elements = parent.query_selector_all("iframe")
        except Exception:
            incomplete = True
            continue
        for element in elements:
            if inspected >= 96:
                incomplete = True
                break
            inspected += 1
            try:
                if not element.evaluate(_VISIBLE_FRAME):
                    continue
                if depth >= 4 or remaining == 0:
                    incomplete = True
                    continue
                remaining -= 1
                frame = element.content_frame()
                if not frame:
                    incomplete = True
                    continue
                notice = frame.evaluate(_FRAME_NOTICE)
            except Exception:
                # A detached frame must not mask an explicit notice in a sibling.
                incomplete = True
                continue
            if notice == "verification":
                return notice
            if notice == "network_error":
                result = "network_error"
            if notice == "login" and result != "network_error":
                result = "login"
            pending.append((frame, depth+1))
    return "unknown" if incomplete and result == "logged_in" else result


_FRAME_NOTICE = r"""
() => {
""" + _STATUS_LABELS + r"""
  const verification = /安全验证|人机验证|验证中心|请完成下列验证|请完成验证|请先完成验证|请完成以下验证/;
  if (identityTitle.test(document.title.replace(/\s/g, "")) || verification.test(document.title)) return "verification";
  let state = "";
  for (const el of document.querySelectorAll(headings+',p,span,div,li,button,a,label,[role="button"],[role="alert"]')) {
    const large = el.childElementCount>2 && !el.matches(headings);
    const text = labelText(el,large);
    const label = large ? "" : text;
    const prompt = promptFor(el,text);
    const verify = prompt === "verification" || identity.test(label) || verification.test(label) || isNoticeHeading(el);
    const error = prompt === "network_error" || offline.test(label);
    const signedOut = login.test(label);
    if (!(verify || error || signedOut) || fromUser(el) || !visible(el)) continue;
    if (verify) return "verification";
    if (error) state = "network_error";
    if (signedOut && !state) state = "login";
  }
  return state;
}
"""


def detect_page(page):
    from backend.embedded import allowed
    if page is None:
        return "closed"
    try:
        if page.is_closed():
            return "closed"
        url = page.url
        if url.startswith(("chrome-error://", "about:neterror")):
            return "network_error"
        if not allowed(url):
            return "unknown"
        result = visible_page_state(page)
        if page.url != url:
            return "unknown"
        if result == "logged_in" and urlsplit(url).hostname not in ("www.douyin.com", "douyin.com", "m.douyin.com"):
            return "unknown"
        return result if result in HINTS else "unknown"
    except Exception:
        # Navigation may have invalidated the page mid-check.
        return "unknown"


def state_payload(state, preview_active=False):
    return {
        "open": state not in ("closed", "busy"),
        "login_state": state,
        "ready": state == "logged_in",
        "hint": HINTS[state],
        "preview_active": preview_active,
    }


def blocked(state):
    return HTTPException(428, HINTS[state], headers={"X-Collector-State": state})


def block_reason(message):
    """VideoWatch.result also holds pre-upgrade human-readable errors."""
    for state, hint in HINTS.items():
        if message == hint and state != "logged_in":
            return state
    if "登录" in (message or "") or "扫码" in (message or ""):
        return "login"
    if "验证" in (message or ""):
        return "verification"
    return "unknown"
