import os
"""Server-owned Chrome. All Playwright operations stay on the collector worker."""
from urllib.parse import urlsplit
import time
import secrets
from fastapi import HTTPException
from pydantic import BaseModel, Field
from backend.config import DATA_DIR

WIDTH,HEIGHT=1280,800

def allowed(url):
    u=urlsplit(url)
    return u.scheme=="https" and (u.hostname=="douyin.com" or (u.hostname or "").endswith(".douyin.com") or u.hostname in ("www.iesdouyin.com","iesdouyin.com"))

def restrict(route):
    req=route.request
    if req.is_navigation_request() and req.frame.parent_frame is None and not allowed(req.url):
        return route.abort()
    route.continue_()

class Gesture(BaseModel):
    frame:str=Field(max_length=64)
    x:int=Field(ge=0,lt=WIDTH)
    y:int=Field(ge=0,lt=HEIGHT)
    end_x:int=Field(ge=0,lt=WIDTH)
    end_y:int=Field(ge=0,lt=HEIGHT)
    wheel:int=Field(default=0,ge=-680,le=680)

class Display:
    def __init__(self):
        self.context=None
        self.page=None
        self.owner=None
        self.ticket=None
        self.pw=None
        self.attention=None

    def stop(self):
        for obj,method in [(self.context,'close'),(self.pw,'stop')]:
            if obj:
                try: getattr(obj,method)()
                except Exception: pass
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
            self.pw=sync_playwright().start()
            self.context=self.pw.chromium.launch_persistent_context(
                str(folder),headless=True,**({"executable_path":os.environ["COLLECTOR_CHROME"]} if os.getenv("COLLECTOR_CHROME") else {"channel":"chrome"}),
                viewport={"width":WIDTH,"height":HEIGHT},locale="zh-CN",
                timezone_id="Asia/Shanghai",accept_downloads=False,
                args=["--mute-audio"],chromium_sandbox=True)
            self.owner=uid
            self.context.set_default_timeout(5500)
            self.context.route("**/*",restrict)
            self.page=self.context.pages[0] if self.context.pages else self.context.new_page()
            self.context.on("page",self.popup)
            return self.context
        except Exception:
            self.stop()
            raise HTTPException(503,"内置 Chrome 启动失败，请检查安装、运行账户和配置目录占用")

    def popup(self,p):
        if p.opener()==self.page:
            self.page=p
            self.ticket=None

    def focus(self,p):
        if self.attention and self.attention!=p and not self.attention.is_closed():
            self.attention.close()
        self.attention=p
        self.page=p
        self.ticket=None
        p.bring_to_front()

    def current(self,uid):
        self.authorize(uid)
        if not self.context: return None
        try:
            if not self.context.browser.is_connected() or not self.context.pages:
                self.stop()
                return None
            if self.page.is_closed():
                self.page=self.context.pages[-1]
                self.ticket=None
            return self.page
        except Exception:
            self.stop()
            return None

    def navigate(self,uid,url):
        if not allowed(url): raise HTTPException(422,"仅支持抖音作品、搜索和主页")
        self.ensure(uid)
        p=self.current(uid)
        self.ticket=None
        try:
            p.goto(url,wait_until="domcontentloaded",timeout=30000)
            p.bring_to_front()
        except Exception:
            raise HTTPException(502,"抖音页面加载失败，请检查服务器网络后重试")
        return p

    def capture(self,uid):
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
            p.mouse.down()
            try: p.mouse.move(cmd.end_x,cmd.end_y,steps=18)
            finally: p.mouse.up()
        return {"ok":True}

display=Display()
