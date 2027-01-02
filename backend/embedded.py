import os
"""Server-owned Chrome. All Playwright operations stay on the collector worker."""
from urllib.parse import urlsplit
import time
import secrets
from fastapi import HTTPException
from pydantic import BaseModel, Field
from backend.config import DATA_DIR
from backend.desktop import Desktop, for_owner

WIDTH,HEIGHT=1280,800

def native_chrome():
    return os.name=="nt" and os.environ.get("WORKBENCH_NATIVE_CHROME")=="1"

def allowed(url):
    u=urlsplit(url)
    return u.scheme=="https" and (u.hostname=="douyin.com" or (u.hostname or "").endswith(".douyin.com") or u.hostname in ("www.iesdouyin.com","iesdouyin.com"))

def restrict(route):
    req=route.request
    if not req.is_navigation_request() or allowed(req.url):
        return route.continue_()
    # In early navigation the frame may not yet exist. Only allow confirmed
    # subframes when the destination is outside the top-level allowlist.
    from playwright.sync_api import Error
    try:
        subframe = req.frame.parent_frame is not None
    except Error:
        subframe = False
    return route.continue_() if subframe else route.abort()

class Gesture(BaseModel):
    frame:str=Field(max_length=64)
    x:int=Field(ge=0,lt=WIDTH)
    y:int=Field(ge=0,lt=HEIGHT)
    end_x:int=Field(ge=0,lt=WIDTH)
    end_y:int=Field(ge=0,lt=HEIGHT)
    wheel:int=Field(default=0,ge=-680,le=680)


class ActiveTabUnavailable(Exception):
    """Do not assume the last tracked page still represents the user's desktop."""


def desktop_tab(pages):
    """Select a foreground tab using visibility flags only, without activating it."""
    visible, focused = [], []
    for page in pages:
        try:
            state = page.evaluate(
                "() => document.visibilityState !== 'visible' ? 0 : document.hasFocus() ? 2 : 1"
            )
        except Exception:
            # During navigation, a missing signal could hide the actual active tab.
            raise ActiveTabUnavailable from None
        if state == 2:
            focused.append(page)
        if state in (1, 2):
            visible.append(page)
    candidates = focused or visible
    if len(candidates) != 1:
        raise ActiveTabUnavailable
    selected = candidates[0]
    if not allowed(selected.url) and not (len(pages) == 1 and selected.url == "about:blank"):
        raise ActiveTabUnavailable
    return selected


class Display:
    def __init__(self):
        self.context=None
        self.page=None
        self.owner=None
        self.ticket=None
        self.pw=None
        self.attention=None
        self.preview=None
        self.desktop=None

    @property
    def preview_active(self):
        return self.preview is not None

    def require_idle(self):
        if self.preview_active:
            raise HTTPException(409,"实时窗口正在使用，请先关闭或返回任务。")

    def stop(self):
        if self.preview_active:
            self.preview.end()
        for obj,method in [(self.context,'close'),(self.pw,'stop')]:
            if obj:
                try: getattr(obj,method)()
                except Exception: pass
        if self.desktop:
            self.desktop.stop()
        self.__init__()

    def authorize(self,uid):
        if self.owner is not None and uid!=self.owner:
            raise HTTPException(409,"此浏览器正在由其他管理员使用")

    def ensure(self,uid):
        self.authorize(uid)
        if self.context:
            try:
                if self.context.browser.is_connected() and self.context.pages:
                    return self.context
            except Exception: pass
            self.stop()
        from playwright.sync_api import sync_playwright
        folder=DATA_DIR/"collector-profiles"/str(int(uid))
        folder.mkdir(parents=True,exist_ok=True)
        try:
            options={"headless":True,"viewport":{"width":WIDTH,"height":HEIGHT},"args":["--mute-audio"]}
            if native_chrome():
                options.pop("viewport")
                options.update(headless=False,no_viewport=True,args=["--mute-audio","--window-size=1320,940",
                    "--no-first-run","--no-default-browser-check"])
            if for_owner(uid):
                self.desktop=Desktop(DATA_DIR)
                options={"headless":False,"no_viewport":True,"env":self.desktop.start(),
                         "args":["--mute-audio","--window-size=1280,920","--window-position=0,0",
                                 "--no-first-run","--no-default-browser-check"]}
            self.pw=sync_playwright().start()
            self.context=self.pw.chromium.launch_persistent_context(
                str(folder),**options,**({"executable_path":os.environ["COLLECTOR_CHROME"]} if os.getenv("COLLECTOR_CHROME") else {"channel":"chrome"}),
                locale="zh-CN",
                timezone_id="Asia/Shanghai",accept_downloads=False,
                chromium_sandbox=True)
            self.owner=uid
            self.context.set_default_timeout(5500)
            self.context.route("**/*",restrict)
            self.page=self.context.pages[0] if self.context.pages else self.context.new_page()
            self.context.on("page",self.popup)
            return self.context
        except HTTPException:
            self.stop()
            raise
        except Exception:
            self.stop()
            raise HTTPException(503,"内置 Chrome 启动失败，请检查安装、运行账户和配置目录占用")

    def popup(self, p):
        owner, opener = self.owner, self.page
        if owner is None or opener is None or p.is_closed() or p.opener() != opener:
            return

        # Some links open an empty tab and assign the target URL later. Keep
        # streaming the original page until the popup's top frame commits.
        def follow(frame):
            if frame != p.main_frame or frame.url in ("", "about:blank"):
                return
            p.remove_listener("framenavigated", follow)
            if (self.owner == owner and self.page == opener and p.context == self.context
                    and not opener.is_closed() and not p.is_closed()
                    and allowed(opener.url) and allowed(frame.url) and allowed(p.url)):
                self.page = p
                self.ticket = None

        p.on("framenavigated", follow)
        follow(p.main_frame)

    def scan_tab(self,uid):
        ctx=self.ensure(uid)
        if not native_chrome() or self.desktop:
            return ctx.new_page()
        # Use Chrome's standard background tab disposition. Never adopt a user tab.
        anchor=self.current(uid)
        if not anchor:raise HTTPException(409,"请重新打开采集浏览器")
        session=ctx.new_cdp_session(anchor)
        target=None
        before=set(ctx.pages)
        try:
            target=session.send("Target.createTarget",{"url":"about:blank","background":True})["targetId"]
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                for page in ctx.pages:
                    if page in before or page.is_closed():continue
                    probe=ctx.new_cdp_session(page)
                    try:
                        if probe.send("Target.getTargetInfo")["targetInfo"]["targetId"]==target:
                            target=None
                            return page
                    finally:
                        probe.detach()
                anchor.wait_for_timeout(40)
            raise HTTPException(409,"后台标签未就绪，请检查采集窗口")
        finally:
            try:
                if target:session.send("Target.closeTarget",{"targetId":target})
            finally:
                session.detach()

    def focus(self,p):
        if self.attention and self.attention!=p and not self.attention.is_closed():
            self.attention.close()
        self.attention=p
        self.page=p
        self.ticket=None
        if not native_chrome():p.bring_to_front()

    def current(self,uid,*,active=False):
        self.authorize(uid)
        if not self.context: return None
        try:
            if not self.context.browser.is_connected() or not self.context.pages:
                self.stop()
                return None
            if self.page.is_closed():
                self.page=self.context.pages[-1]
                self.ticket=None
        except Exception:
            self.stop()
            return None
        # The 24ms desktop event pump only needs a live page. Inspect tab focus
        # on explicit status/window calls, never on every preview frame.
        if active and self.desktop:
            selected = desktop_tab(self.context.pages)
            if selected != self.page:
                self.page = selected
                self.ticket = None
        return self.page

    def navigate(self,uid,url):
        self.require_idle()
        if not allowed(url): raise HTTPException(422,"仅支持抖音作品、搜索和主页")
        self.ensure(uid)
        try:
            p=self.current(uid,active=True)
        except ActiveTabUnavailable:
            raise HTTPException(409,"请先选中抖音页面，再重试。") from None
        self.ticket=None
        try:
            p.goto(url,wait_until="domcontentloaded",timeout=30000)
            p.bring_to_front()
        except Exception:
            raise HTTPException(502,"抖音页面加载失败，请检查服务器网络后重试")
        return p

    def capture(self,uid):
        self.require_idle()
        if self.desktop: raise HTTPException(409,"请直接在独立 Chrome 中操作。")
        p=self.current(uid)
        if not p or not allowed(p.url): raise HTTPException(409,"请先打开内置浏览器")
        p.bring_to_front()
        url=p.url
        data=p.screenshot(type="jpeg",quality=79,timeout=6000)
        if p.url!=url: raise HTTPException(409,"页面正在跳转，请刷新画面")
        key=secrets.token_hex(12)
        self.ticket=(key,p,url,time.monotonic())
        return key,data

    def interact(self,uid,cmd):
        self.require_idle()
        if self.desktop: raise HTTPException(409,"请直接在独立 Chrome 中操作。")
        p=self.current(uid)
        t=self.ticket
        self.ticket=None
        if not t or t[0]!=cmd.frame or p!=t[1] or not p or t[2]!=p.url or not allowed(p.url) or time.monotonic()-t[3]>20:
            raise HTTPException(409,"页面已变化，请刷新后再操作")
        p.mouse.move(cmd.x,cmd.y)
        if cmd.wheel:
            p.mouse.wheel(0,cmd.wheel)
        elif abs(cmd.end_x-cmd.x)+abs(cmd.end_y-cmd.y)<6:
            p.mouse.click(cmd.x,cmd.y)
        else:
            raise HTTPException(409,"请刷新工作台，使用实时窗口进行手动拖动。")
        return {"ok":True}

display=Display()
