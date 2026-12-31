"""Run `python tests/browser_stream.py` to test live preview entirely offline.

A real workbench on a temporary loopback port controls a second Chromium on
the collector worker. The latter is offline and every navigation is fulfilled
from a string. Both browsers use temporary profiles. No external service,
credentials, platform page, screenshots or production database are needed.
"""

from contextlib import contextmanager
import secrets
import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from browser_smoke import local_app

CHROMIUM_ARGS = ["--disable-background-networking",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
FIXTURE = """<!doctype html><meta charset=utf-8><title>Color block</title>
<style>
  html { background:white }
  #box {position:fixed;left:260px;top:260px;width:130px;height:110px;
        transform:translate(-50%,-50%);background:#124aff}
  #button,iframe {position:fixed;top:278px;width:100px;height:44px;
                  border:0;padding:0;background:#124aff;color:white}
  #button {left:430px}
  iframe {left:750px}
</style>
<div id="box"></div>
<button id="button" type="button">Test</button>
<iframe title="Offline frame" srcdoc="<button style='position:fixed;inset:0;width:100%;height:100%;
  background:#124aff;color:white;border:0;padding:0' onclick='parent.hit(this,1)'>Frame</button>"></iframe>
<script>
const box = document.getElementById("box");
window.tracking = {down:0,move:0,up:0,wheel:0,held:false,clicks:[0,0],pressedMoves:0};
function hit(button, index) {
  const count = ++tracking.clicks[index];
  button.style.background = count % 2 ? "#00cb20" : "#124aff";
}
document.getElementById("button").onclick = e => hit(e.currentTarget, 0);
document.getElementById("button").onmousemove = e => {
  if (e.buttons & 1) tracking.pressedMoves++;
};
box.onmousedown = e => {
  tracking.held = true; tracking.down++; box.style.background = "#00cb20";
};
window.onmousemove = e => {
  if (!tracking.held || !(e.buttons & 1)) return;
  tracking.move++;
  box.style.left = e.clientX + "px"; box.style.top = e.clientY + "px";
};
window.onmouseup = () => {
  if (!tracking.held) return;
  tracking.held = false; tracking.up++; box.style.background = "#f22616";
};
window.onwheel = () => { tracking.wheel++ };
</script>"""


@contextmanager
def offline_display(uid):
    from backend.routers.collector import display, worker

    def setup():
        display.pw = sync_playwright().start()
        browser = display.pw.chromium.launch(args=CHROMIUM_ARGS)
        ctx = browser.new_context(viewport={"width": 1280, "height": 800},
                                  service_workers="block", offline=True)
        display.context = ctx
        display.owner = uid

        def local_fixture(route):
            if route.request.is_navigation_request():
                route.fulfill(body=FIXTURE, content_type="text/html; charset=utf-8")
            else:
                route.abort()

        ctx.route("**/*", local_fixture)
        display.page = ctx.new_page()
        # Supply a permitted origin entirely through the offline route.
        display.page.goto("https://www.douyin.com/")
        assert display.page.title() == "Color block"

    def offline_only(owner):
        # Never fall through to the production persistent-profile launcher.
        display.authorize(owner)
        if not display.context or not display.context.browser.is_connected():
            raise RuntimeError("Offline fixture closed unexpectedly")
        return display.context

    def read():
        return display.page.evaluate("window.tracking")

    def stats():
        return worker.submit(read).result(timeout=5)

    with patch.object(display, "ensure", offline_only):
        try:
            worker.submit(setup).result(timeout=20)
            yield stats
        finally:
            worker.submit(display.stop).result(timeout=10)


def wait_for_color(page, point, channel):
    """Sample the displayed JPEG itself, with tolerance for compression."""
    page.wait_for_function("""([x, y, channel]) => {
        const img = document.querySelector('#screen-img');
        if (!img.complete || !img.naturalWidth || img.hidden) return false;
        const c = document.createElement("canvas");
        c.width = c.height = 1;
        const ctx = c.getContext("2d");
        ctx.drawImage(img, x*img.naturalWidth/1280, y*img.naturalHeight/800, 1, 1, 0, 0, 1, 1);
        const rgb = ctx.getImageData(0,0,1,1).data;
        return rgb[channel] > 165 && rgb[(channel+1)%3] < 110 && rgb[(channel+2)%3] < 110;
    }""", arg=[*point, channel], timeout=7000)


def check_exclusive(page, token):
    # A second tab must not receive the active stream, even for the same user.
    outcome = page.evaluate("""token => new Promise(resolve => {
        const ws = new WebSocket('ws://' + location.host + '/api/collector/live');
        const timer = setTimeout(() => { resolve("timeout"); ws.close() }, 4000);
        ws.onopen = () => ws.send(JSON.stringify({token}));
        ws.onmessage = e => {
            if (typeof e.data !== "string" || e.data.length > 1024) {
                resolve("received image"); ws.close()
            }
        };
        ws.onclose = () => { clearTimeout(timer); resolve("closed") };
    })""", token)
    assert outcome == "closed", f"Unexpected second viewer result: {outcome}"


def wait_for_stats(stats, predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = stats()
        if predicate(state):
            return
        time.sleep(.04)
    raise AssertionError(f"Unexpected collector input state: {state}")


def exercise(page, base, password):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
    page.set_default_timeout(7000)
    page.goto(base)
    page.fill("#login-username", "smoke-admin")
    page.fill("#login-password", password)
    with page.expect_response(base + "/api/auth/login") as logged_in:
        page.click("#login-view .btn-primary")
    account = logged_in.value.json()
    expect(page.locator("#kpi-cards .kpi-card").first).to_be_visible()

    # Additional account exists only in local_app's disposable SQLite database.
    other = {"username": "other-preview", "password": secrets.token_urlsafe(20)}
    created = page.request.post(base + "/api/auth/users",
        headers={"Authorization": "Bearer " + account["access_token"]},
        data={**other, "role": "admin", "display_name": "Second viewer"})
    assert created.ok
    second = page.request.post(base + "/api/auth/login", data=other).json()

    screen = page.locator("#screen-img")
    modal = page.locator("#screen-box")

    def open_stream():
        with page.expect_websocket() as socket:
            page.locator("#open-login").click()
        assert socket.value.url == base.replace("http://", "ws://") + "/api/collector/live"
        expect(modal).to_be_visible()
        expect(screen).to_be_visible()

    def move(x, y):
        rect = screen.bounding_box()
        point = (rect["x"] + x * rect["width"] / 1280,
                 rect["y"] + y * rect["height"] / 800)
        page.mouse.move(*point)
        return point

    with offline_display(account["user"]["id"]) as stats:
        page.locator('[data-tab="radar"]').click()
        page.locator("#radar-st-browser").click()
        open_stream()
        wait_for_color(page, (260, 260), 2)
        check_exclusive(page, account["access_token"])
        check_exclusive(page, second["access_token"])
        print("PASS local login, preview and exclusive stream", flush=True)

        # Exercise the actual displayed image, including its offsets after zoom.
        # Sample the color away from the label after every press; a duplicate
        # would revert the color and increment the counter a second time.
        page.set_viewport_size({"width": 1095, "height": 711})
        zoom = page.locator("#zoom-login")
        expected = [0, 0]
        normal_width = screen.bounding_box()["width"]
        for enlarged in (False, True):
            if enlarged:
                zoom.click()
                expect(zoom).to_have_text("适应窗口")
                assert screen.bounding_box()["width"] > normal_width
            for index, x in enumerate((480, 800)):
                for jitter in (False, True):
                    px, py = move(x, 300)
                    page.mouse.down()
                    if jitter:
                        # Small unintentional hand movement while the button is held.
                        page.mouse.move(px + 2, py + 1)
                    page.mouse.up()
                    expected[index] += 1
                    wait_for_color(page, (x - 38, 300), 1 if expected[index] % 2 else 2)
                    expect(page.locator("#input-note")).to_have_text("远端浏览器已接收")
                    assert stats()["clicks"] == expected, stats()
                    assert stats()["pressedMoves"] == 0, stats()
            size = "zoomed" if enlarged else "fit"
            print(f"PASS 1095x711 {size} button and iframe clicks, with and without jitter", flush=True)
        zoom.click()
        # A web view can omit pointer capture, or deliver only a native click.
        stage = page.locator("#screen-box .screen-stage")
        stage.evaluate('el => el.setPointerCapture = () => {throw new Error("no capture")}')
        px, py = move(480,300)
        page.mouse.click(px,py)
        wait_for_color(page,(442,300),1)
        expected[0] += 1
        assert stats()["clicks"] == expected
        page.wait_for_function("() => performance.now() > ignoreClickUntil")
        stage.dispatch_event("click", {"clientX": int(px), "clientY": int(py), "button": 0})
        wait_for_color(page,(442,300),2)
        expected[0] += 1
        assert stats()["clicks"] == expected
        stage.evaluate('el => delete el.setPointerCapture')
        # A stale user action gets explicit feedback. It must never be retried.
        page.evaluate("() => { const prev=screenPage; screenPage+=1; sendPointer('click',{x:480,y:300}); screenPage=prev; }")
        expect(page.locator("#input-note")).to_have_text("画面已变化，操作未送达")
        assert stats()["clicks"] == expected
        print("PASS no pointer capture, click-only view and stale-click rejection", flush=True)
        page.set_viewport_size({"width": 1440, "height": 1000})

        move(260, 260)
        page.mouse.down()
        wait_for_color(page, (260, 260), 1)
        for point in ((470, 340), (750, 450)):
            move(*point)
            wait_for_color(page, point, 1)
        state = stats()
        assert state["held"] and state["down"] == 1 and state["move"] >= 2 and not state["up"], state
        print("PASS two intermediate moves rendered before mouseup", flush=True)

        page.mouse.up()
        wait_for_color(page, (750, 450), 0)
        state = stats()
        assert not state["held"] and state["up"] == 1, state
        page.mouse.wheel(0, 100)
        wait_for_stats(stats, lambda s: s["wheel"] >= 1)
        page.locator("#close-login").click()
        expect(modal).to_be_hidden()
        expect(screen).to_be_hidden()
        print("PASS release, wheel and close", flush=True)

        # Even after the viewer closes, a different user cannot attach to
        # the original user's open browser.
        check_exclusive(page, second["access_token"])
        open_stream()
        wait_for_color(page, (750, 450), 0)
        move(750, 450)
        page.mouse.down()
        wait_for_color(page, (750, 450), 1)
        assert stats()["held"]
        page.close()
        wait_for_stats(stats, lambda s: not s["held"] and s["up"] == 2)
        assert stats()["clicks"] == expected
        print("PASS owner isolation, reconnect and release on disconnect", flush=True)
    assert not errors, "\n".join(errors)


def main():
    with local_app() as (base, password), sync_playwright() as play:
        browser = play.chromium.launch(args=CHROMIUM_ARGS)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000},
                                    locale="zh-CN", service_workers="block")
            exercise(page, base, password)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
