"""Exclusive live preview and an optional local desktop for its administrator."""
import asyncio
from collections import deque
import json
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field

from backend.auth import get_current_user, require_admin
from backend.database import SessionLocal
from backend.desktop import for_owner
from backend.embedded import display, WIDTH, HEIGHT, allowed, native_chrome
from backend.routers.collector import worker

router = APIRouter(prefix="/api/collector")
AUTH_INTERVAL = 12
TICKET_LIFETIME = 20


class Pointer(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    kind: Literal["click","down","move","up","cancel","wheel","hover","focus"]
    page: int = Field(ge=1)
    receipt: int = Field(default=0,ge=0,le=2147483647)
    x: int = Field(ge=0,lt=WIDTH)
    y: int = Field(ge=0,lt=HEIGHT)
    wheel: int = Field(default=0,ge=-680,le=680)


def user_id(token):
    credentials = HTTPAuthorizationCredentials(scheme="Bearer",credentials=token)
    with SessionLocal() as db:
        return require_admin(get_current_user(credentials,db)).id


def local_origin(ws):
    host=ws.headers.get("host","").lower()
    scheme="https" if ws.url.scheme=="wss" else "http"
    return (ws.client is not None and ws.client.host in ("127.0.0.1","::1")
            and ws.url.hostname in ("localhost","127.0.0.1","::1")
            and ws.headers.get("origin","")==scheme+"://"+host)


class Preview:
    """Every method touching the page runs on the collector's single worker."""
    def __init__(self,uid):
        self.uid=uid
        self.page=None
        self.url=""
        self.version=0
        self.down=False
        self.position=None
        self.last_frame=0
        self.last_input=0
        self.receipt=0
        self.observe_until=0
        self.notice=None
        self.listeners={
            "requestfailed":self.on_failure,
            "response":self.on_response,
            "pageerror":self.on_error,
        }

    def note(self,kind):
        # A page-wide warning only. Never collect URLs, response bodies, form
        # contents, exception details, or try to infer an authentication result.
        if self.receipt and time.monotonic()<self.observe_until:
            self.notice={"forReceipt":self.receipt,"warning":kind}
            self.receipt=0

    def on_failure(self,request):
        if (request.resource_type in ("document","script","xhr","fetch")
                and request.failure!="net::ERR_ABORTED"):
            self.note("network")

    def on_response(self,response):
        if response.status>=400 and response.request.resource_type in ("document","script","xhr","fetch"):
            self.note("http")

    def on_error(self,_):
        self.note("script")

    def detach(self):
        if self.page:
            for name,handler in self.listeners.items():
                self.page.remove_listener(name,handler)

    def claim(self):
        if display.desktop:
            raise HTTPException(409,"请直接在独立 Chrome 中操作。")
        if display.preview_active:
            raise HTTPException(409,"另一窗口正在使用实时画面，请先关闭原窗口。")
        page=display.current(self.uid)
        if not page or not allowed(page.url):
            raise HTTPException(409,"请先打开抖音登录窗口。")
        if not native_chrome():page.bring_to_front()
        display.ticket=None
        display.preview=self
        self.update_page(page)

    def update_page(self,page):
        if self.page!=page or self.url!=page.url:
            self.release_mouse()
            if self.page!=page:
                self.detach()
                for name,handler in self.listeners.items():
                    page.on(name,handler)
            self.page=page
            self.url=page.url
            self.version+=1
            self.last_frame=0
            self.position=None

    def current(self):
        if display.preview is not self:
            raise HTTPException(409,"实时画面已关闭。")
        page=display.current(self.uid)
        if not page or not allowed(page.url):
            raise HTTPException(409,"当前页面不可用，请重新连接。")
        self.update_page(page)
        return page

    def release_mouse(self):
        if self.down:
            self.down=False
            try:
                self.page.mouse.up()
            except Exception:
                pass

    def end(self):
        if display.preview is self:
            self.release_mouse()
            display.preview=None
            self.detach()

    def pump(self):
        # Sync Playwright dispatches routed network requests only while its
        # own event loop is running. Keep it alive independently of JPEG ACKs.
        page=self.current()
        try:
            page.wait_for_timeout(18)
        except Exception:
            if not page.is_closed():
                raise

    def frame(self):
        page=self.current()
        original=self.version
        recent=self.down or time.monotonic()-self.last_input<1.2
        image=page.screenshot(type="jpeg",quality=53 if recent else 68,timeout=2800)
        if self.current()!=page or self.version!=original:
            return None
        self.last_frame=time.monotonic()
        return self.version,image

    def apply(self,cmd):
        page=self.current()
        if cmd.kind=="cancel":
            self.release_mouse()
            return
        if native_chrome():
            if cmd.kind!="focus" or cmd.page!=self.version:return False
            page.bring_to_front()
            return True
        if cmd.page!=self.version or not self.last_frame or time.monotonic()-self.last_frame>8:
            self.release_mouse()
            return False
        self.last_input=time.monotonic()
        if cmd.kind=="focus":
            if not native_chrome() or self.down:return False
            page.bring_to_front()
            return True
        point=(cmd.x,cmd.y)
        if cmd.kind in ("click","up"):
            self.receipt=cmd.receipt
            self.observe_until=self.last_input+5
            self.notice=None
        if cmd.kind=="click":
            if self.down:
                self.release_mouse()
                return False
            # A short tap is a single user command. Never replay an unconfirmed tap.
            page.mouse.click(*point)
            self.position=point
            return True
        if cmd.kind=="down":
            if not self.down:
                page.mouse.move(*point)
                self.position=point
                self.down=True
                page.mouse.down()
        elif cmd.kind=="up":
            if not self.down:
                return False
            try:
                if point!=self.position:
                    page.mouse.move(*point)
                    self.position=point
            finally:
                self.down=False
                page.mouse.up()
            return True
        elif (cmd.kind=="move" and self.down) or (cmd.kind=="hover" and not self.down):
            if point!=self.position:
                page.mouse.move(*point)
                self.position=point
        elif cmd.kind=="wheel" and not self.down:
            page.mouse.move(*point)
            self.position=point
            page.mouse.wheel(0,cmd.wheel)


class DesktopLease:
    """Hold the browser for one owner, including legacy external viewers."""
    def __init__(self,uid):
        self.uid=uid
        self.ticket_file = None

    def claim(self):
        if display.preview_active:
            raise HTTPException(409,"已有工作台正在使用独立 Chrome。")
        page=display.current(self.uid)
        if not page or not display.desktop or display.owner != self.uid or not for_owner(self.uid):
            raise HTTPException(409,"独立 Chrome 已关闭，请重新打开。")
        # The display already shows the selected tab. Reconnecting must not
        # promote a previously cached tab over the one the owner is using.
        self.desktop = display.desktop
        self.process = self.desktop.process
        display.preview=self

    def active(self):
        return (display.preview is self and display.owner == self.uid and for_owner(self.uid)
                and display.desktop is self.desktop and self.process is not None
                and self.desktop.process is self.process and self.process.poll() is None)

    def issue_ticket(self):
        if not self.active():
            raise ConnectionError("Desktop unavailable")
        ticket = self.desktop.issue_ticket(self.process)
        self.ticket_file = self.desktop.viewer_file
        return ticket

    def revoke_ticket(self):
        if self.ticket_file is not None:
            self.ticket_file.unlink(missing_ok=True)
            self.ticket_file = None

    def end(self):
        if display.preview is self:
            try:
                self.revoke_ticket()
            finally:
                display.preview=None


async def watch_desktop(lease, token):
    next_check = time.monotonic() + AUTH_INTERVAL
    expires = time.monotonic() + TICKET_LIFETIME
    while lease.active():
        if lease.ticket_file is not None and time.monotonic() >= expires:
            await asyncio.get_running_loop().run_in_executor(worker,lease.revoke_ticket)
        if time.monotonic() >= next_check:
            if user_id(token) != lease.uid:
                raise HTTPException(403, "请重新登录工作台")
            next_check = time.monotonic() + AUTH_INTERVAL
        await asyncio.sleep(min(.25, AUTH_INTERVAL))


async def receive_desktop(ws, lease, writer):
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect" or message.get("text") == "end":
            return
        data = message.get("bytes")
        if data is None or writer is None or not lease.active():
            raise HTTPException(409, "桌面连接已关闭。")
        writer.write(data)
        await asyncio.wait_for(writer.drain(), timeout=10)


async def send_desktop(ws, lease, reader):
    while True:
        data = await reader.read(65536)
        if not data or not lease.active():
            return
        await asyncio.wait_for(ws.send_bytes(data), timeout=10)


async def desktop_stream(ws, lease, token, reader, writer):
    # No parsing, recording, or logging of desktop traffic. End the entire
    # connection when either transport or the authorization guard finishes.
    tasks = [asyncio.create_task(receive_desktop(ws, lease, writer)),
             asyncio.create_task(watch_desktop(lease, token))]
    if reader is not None:
        tasks.append(asyncio.create_task(send_desktop(ws, lease, reader)))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def stream(ws,preview,token):
    loop=asyncio.get_running_loop()
    events=deque()
    changed=asyncio.Event()
    outstanding=0
    last_ack=time.monotonic()

    async def receive():
        nonlocal outstanding,last_ack
        try:
            while True:
                text=await ws.receive_text()
                if len(text)>320:
                    raise ValueError
                if text=="ack":
                    outstanding=max(0,outstanding-1)
                    last_ack=time.monotonic()
                elif text=="end":
                    return
                else:
                    cmd=Pointer.model_validate_json(text)
                    # Coalesce only consecutive moves. Never lose a press or release.
                    if cmd.kind in ("move","hover") and events and events[-1].kind==cmd.kind:
                        events.pop()
                    if len(events)>=30:
                        raise ValueError
                    events.append(cmd)
                changed.set()
        finally:
            changed.set()

    async def dispatch():
        try:
            while True:
                await loop.run_in_executor(worker,preview.pump)
        finally:
            changed.set()

    reader=asyncio.create_task(receive())
    dispatcher=asyncio.create_task(dispatch())
    try:
        next_check=next_frame=preview.last_frame=0
        version=0
        while not reader.done() and not dispatcher.done():
            now=time.monotonic()
            if now>=next_check:
                if user_id(token)!=preview.uid:
                    raise HTTPException(403,"请重新登录工作台")
                next_check=now+12
            if outstanding and now-last_ack>12:
                raise HTTPException(408,"画面连接超时，请重新连接。")
            if preview.notice:
                notice=preview.notice
                preview.notice=None
                await ws.send_json(notice)
            for _ in range(min(6,len(events))):
                cmd=events.popleft()
                applied=await loop.run_in_executor(worker,preview.apply,cmd)
                if cmd.receipt and cmd.kind in ("click","up","focus"):
                    await ws.send_json({"receipt":cmd.receipt,"applied":applied is True})
                delay=.015 if cmd.kind in ("click","up") else .05
                next_frame=min(next_frame,time.monotonic()+delay)
            now=time.monotonic()
            if native_chrome():
                # Hold the exclusive viewer lease without capturing the user's window.
                if preview.version!=version:
                    version=preview.version
                    await ws.send_json({"page":version,"nativeOnly":True})
                next_frame=now+.45
            elif outstanding<2 and now>=next_frame:
                frame=await loop.run_in_executor(worker,preview.frame)
                if not frame:
                    continue
                current,image=frame
                if current!=version:
                    version=current
                    await ws.send_json({"page":version,**({"native":True} if native_chrome() else {})})
                if not outstanding:
                    last_ack=time.monotonic()
                outstanding+=1
                await asyncio.wait_for(ws.send_bytes(image),timeout=5)
                recent=preview.down or now-preview.last_input<1.2
                next_frame=now+(0.075 if recent else 0.45)
                continue
            if events:
                continue
            changed.clear()
            wait=0.45 if outstanding>=2 else max(.005,min(next_frame-now,.45))
            try:
                await asyncio.wait_for(changed.wait(),timeout=wait)
            except asyncio.TimeoutError:
                pass
        if dispatcher.done():
            await dispatcher
        await reader
    finally:
        reader.cancel()
        dispatcher.cancel()
        await asyncio.gather(reader,dispatcher,return_exceptions=True)


@router.websocket("/live")
async def live(ws: WebSocket):
    if not local_origin(ws):
        return await ws.close(code=1008)
    protocols = ws.scope.get("subprotocols", [])
    await ws.accept(subprotocol="binary" if "binary" in protocols else None)
    preview=None
    error=None
    reader=writer=None
    binary_started=False
    loop=asyncio.get_running_loop()
    try:
        first=await asyncio.wait_for(ws.receive_text(),timeout=5)
        if len(first)>4096:
            raise ValueError
        body=json.loads(first)
        if (not isinstance(body,dict) or not isinstance(body.get("token"),str)
                or set(body)-{"token","desktop"} or type(body.get("desktop",False)) is not bool):
            raise ValueError
        token=body["token"]
        uid=user_id(token)
        desktop=body.get("desktop",False)
        if desktop and not for_owner(uid):
            raise HTTPException(403,"此账号未分配独立桌面。")
        if desktop and "workbench.v13" not in protocols:
            raise HTTPException(409,"桌面连接已升级，请刷新工作台后再打开。")
        preview=DesktopLease(uid) if for_owner(uid) else Preview(uid)
        await loop.run_in_executor(worker,preview.claim)
        if isinstance(preview,DesktopLease):
            if not preview.active() or user_id(token)!=uid:
                raise HTTPException(409,"独立 Chrome 已关闭，请重新打开。")
            if desktop:
                try:
                    ticket = await loop.run_in_executor(worker,preview.issue_ticket)
                    reader,writer=await preview.desktop.connect_viewer(preview.process)
                except OSError:
                    raise HTTPException(503,"独立桌面未就绪，请检查显示服务。") from None
                if not preview.active() or user_id(token)!=uid:
                    raise HTTPException(409,"独立 Chrome 已关闭，请重新打开。")
                await asyncio.wait_for(ws.send_json({"desktop":True,"ticket":ticket}), timeout=3)
                del ticket
            else:
                await ws.send_json({"desktop":True})
            binary_started=desktop
            await desktop_stream(ws,preview,token,reader,writer)
        else:
            await stream(ws,preview,token)
    except WebSocketDisconnect:
        pass
    except HTTPException as exc:
        error=exc.detail
    except Exception:
        error="实时连接已中断，请重新连接。"
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1)
            except (OSError, asyncio.TimeoutError):
                writer.transport.abort()
        if preview:
            await loop.run_in_executor(worker,preview.end)
        try:
            if error and not binary_started:
                await ws.send_json({"error":error})
            await ws.close(code=1008 if error else 1000)
        except (WebSocketDisconnect,RuntimeError,OSError):
            pass
