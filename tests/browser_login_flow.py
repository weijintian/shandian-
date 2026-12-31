"""Run `python tests/browser_login_flow.py` with a local Playwright Chromium.

Only authentication, the workbench UI and read-only app data use the temporary
FastAPI instance. All collector operations are intercepted before dispatch.
"""

import argparse
import json
import re
import secrets
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser_smoke import local_app


CITY = "天津"
KEYWORD = "周六体验课"
TERMS = "预约，多少钱，地址"
MINUTES = 15
HINTS = {
    "closed": "尚未打开，请打开登录窗口。",
    "login": "请用抖音 App 扫码登录。",
    "verification": "需要人工验证，请完成后再检查。",
    "unknown": "暂时无法确认登录状态，请重新检查。",
    "network_error": "网络连接失败，请检查网络后重试。",
    "busy": "浏览器正忙，请稍后重试。",
    "logged_in": "已登录，确认后可继续启动任务。",
}
WINDOW = "/api/collector/window/"
AUTO = "/api/collector/auto"
TASKS = "/api/radar/tasks"
TRIAL = TASKS + "/20/run?limit=20"
# A local module stub exercises the UI contract only. There is no server
# desktop, RFB implementation, desktop credential file or network traffic.
MOCK_RFB = """
export default class RFB extends EventTarget {
    constructor(target, socket, options) {
        super();
        if (options?.shared !== false || options?.credentials?.password !== 'testOnly') {
            throw Error('Expected exclusive offline desktop fixture');
        }
        this.socket = socket;
        this.canvas = document.createElement('canvas');
        this.canvas.width = 800;
        this.canvas.height = 440;
        this.canvas.style.maxWidth = '100%';
        const ctx = this.canvas.getContext('2d');
        ctx.fillStyle = '#e6effc';
        ctx.fillRect(0, 0, 800, 440);
        ctx.fillStyle = '#314f79';
        ctx.font = '22px sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('离线测试画面', 400, 220);
        target.appendChild(this.canvas);
        socket.addEventListener('close', () => this.disconnect());
        // Hold the mock handshake so the test can inspect the UI before
        // connect, without relying on an arbitrary timer or a password form.
        window.finishOfflineHandshake = () => {
            delete window.finishOfflineHandshake;
            if (!this.closed) this.dispatchEvent(new Event('connect'));
        };
    }
    disconnect() {
        if (this.closed) return;
        this.closed = true;
        this.canvas.remove();
        if(this.socket.readyState===WebSocket.OPEN)this.socket.send("end");
        this.socket.close(1000, "done");
        this.dispatchEvent(new CustomEvent('disconnect', {detail: {clean: true}}));
    }
    focus() {}
}
"""


def create_account(request, base, password):
    """Create an admin in the disposable DB. Do not reuse a platform session."""
    auth = request.post(base + "/api/auth/login", data={"username": "smoke-admin", "password": password})
    assert auth.status == 200
    account = dict(username="login-flow-admin", display_name="登录流程测试",
                   password=secrets.token_urlsafe(24), role="admin")
    result = request.post(
        base + "/api/auth/users", data=account,
        headers={"Authorization": "Bearer " + auth.json()["access_token"]},
    )
    assert result.status == 200 and result.json()["role"] == "admin"
    return {**account, "id": result.json()["id"]}


def exercise(page, base, account, *, desktop=False, screenshot=None):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(6000)
    state = "closed"
    claimed_elsewhere = False
    current_socket = None
    submissions = []
    can_start = False
    run_requests, watch_requests = [], []
    trial_confirmed = False
    mine = dict(
        id=20, mode="browser", platform="douyin", task_type="keyword",
        target_value=KEYWORD, city_filter=CITY, search_query=f"{CITY} {KEYWORD}",
        state="verification", auto=False, block_reason="verification",
        owner_id=account["id"], owner_name=account["display_name"],
        can_manage=True, can_takeover=False, total_leads=0,
        result=HINTS["verification"], terms=TERMS, minutes=MINUTES,
    )
    # Use a plain synthetic frame instead of a platform image, link or QR code.
    page.set_content("<h1>离线测试画面</h1>")
    frame = page.screenshot(clip={"x": 0, "y": 0, "width": 1280, "height": 800})
    stream_events = []
    expected_stream = ["open", "end"] if desktop else ["open", "ack", "end"]

    def offline_stream(socket):
        nonlocal current_socket
        if socket.url != base.replace("http:", "ws:") + "/api/collector/live":
            errors.append("Unexpected websocket")
            return socket.close()
        current_socket = socket

        # Close frames may omit optional code/reason in Playwright's routed sockets.
        # Observe the mock desktop's disconnect via its explicit end message.
        def on_message(message):
            if message == "end":
                stream_events.append("end")
                return socket.close()
            if message == "ack":
                stream_events.append("ack")
            elif not stream_events:
                hello = json.loads(message)
                if hello.get("desktop", False) is not desktop or not hello.get("token"):
                    errors.append("Unexpected desktop flag on the first message")
                    return socket.close()
                if desktop and set(hello) != {"token", "desktop"}:
                    errors.append("Unexpected desktop handshake fields")
                    return socket.close()
                stream_events.append("open")
                if desktop:
                    socket.send('{"desktop":true,"ticket":"testOnly"}')
                else:
                    socket.send('{"page":1}')
                    socket.send(frame)
            else:
                errors.append("Unexpected input sent to the login window")

        socket.on_message(on_message)

    def offline(route):
        nonlocal state
        req = route.request
        if not req.url.startswith(base + "/"):
            return route.abort()
        path = urlsplit(req.url).path
        if path == TASKS and req.method == "GET" and len(submissions) >= 2:
            return route.fulfill(json=[mine])
        if path.endswith("/watch"):
            watch_requests.append(req.url)
            return route.fulfill(json={})
        if path.endswith("/run"):
            run_requests.append((req.method, req.url))
            if not trial_confirmed or len(run_requests) != 1:
                errors.append("Unexpected trial submission")
                return route.abort()
            if stream_events != expected_stream:
                errors.append("Trial submitted before releasing the preview")
            stream_events.clear()
            state = "verification"
            return route.fulfill(
                status=428, headers={"X-Collector-State": "verification"},
                json={"detail": HINTS[state]},
            )
        if req.method == "POST" and path in (WINDOW + "status", WINDOW + "view"):
            if path.endswith("/view") and state == "closed":
                state = "login"
            return route.fulfill(json={
                "open": state != "closed", "login_state": state,
                "hint": HINTS[state], "ready": state == "logged_in",
                "desktop": desktop, "preview_active": claimed_elsewhere or (
                    "open" in stream_events and "end" not in stream_events
                ),
            })
        if req.method == "POST" and path == AUTO:
            payload = req.post_data_json
            submissions.append(payload)
            if payload.get("enabled") is not False and (not can_start or state != "logged_in"):
                errors.append(f"Premature start while in state {state}")
                return route.fulfill(status=428, json={"detail": HINTS[state]})
            return route.fulfill(json={
                "id": 20, "mode": "browser", "auto": payload["enabled"],
                "city_filter": CITY, "search_query": f"{CITY} {KEYWORD}",
            })
        # Only standard local UI resources, read-only data and login may pass.
        if path.startswith("/api/collector/") or (
            req.method != "GET" and (path, req.method) != ("/api/auth/login", "POST")
        ):
            errors.append(f"Unexpected action: {req.method} {path}")
            return route.abort()
        return route.continue_()

    page.context.route("**/*", offline)
    page.context.route("**/static/vendor/novnc.js*", lambda route: (
        route.fulfill(body=MOCK_RFB, content_type="text/javascript")
        if route.request.url.startswith(base + "/static/") else route.abort()
    ))
    page.context.route_web_socket("**/*", offline_stream)
    page.goto(base)
    page.fill("#login-username", account["username"])
    page.fill("#login-password", account["password"])
    page.click("#login-view .btn-primary")
    expect(page.locator("#kpi-cards .kpi-card").first).to_be_visible()
    page.click('[data-tab="radar"]')
    page.click("#radar-st-browser")

    def fill_editor():
        expect(page.locator("#auto-mode")).to_have_value("browser")
        expect(page.locator("#auto-kind")).to_have_value("keyword")
        page.fill("#auto-city", CITY)
        page.fill("#edge-link", KEYWORD)
        page.fill("#comment-terms", TERMS)
        page.select_option("#auto-minutes", str(MINUTES))

    def intact():
        expect(page.locator("#auto-city")).to_have_value(CITY)
        expect(page.locator("#edge-link")).to_have_value(KEYWORD)
        expect(page.locator("#comment-terms")).to_have_value(TERMS)
        expect(page.locator("#auto-minutes")).to_have_value(str(MINUTES))

    def validate(payload, enabled):
        for key, value in dict(
            text=KEYWORD, city_filter=CITY, minutes=MINUTES, terms=TERMS,
            mode="browser", kind="keyword", enabled=enabled,
        ).items():
            assert payload[key] == value, f"Incorrect {key} in collector request"

    modal = page.locator("#screen-box")
    status = page.locator("#login-state-text")
    guide = page.locator("#login-guide")
    check = page.locator("#check-login")
    proceed = page.locator("#continue-after-login")
    desktop_fields = page.locator('#desktop-password-form, #desktop-password, #screen-box input[type="password"]')
    expect(desktop_fields).to_have_count(0)
    canvas = page.locator("#desktop-screen canvas")
    if desktop:
        # A cold browser may first return busy. Polling may only read status.
        state = "busy"
        page.click("#refresh-account")
        expect(page.locator("#edge-state")).to_have_attribute("data-state", "busy")
        expect(page.locator("#edge-info")).to_contain_text("自动重新检查")
        state = "closed"
        expect(page.locator("#edge-state")).to_have_attribute("data-state", "closed", timeout=6500)
        expect(modal).to_be_hidden()
        assert not submissions and not stream_events
        state="unknown"
        page.click("#refresh-account")
        expect(page.locator("#edge-state")).to_have_attribute("data-state", "unknown")
        state="closed"
        expect(page.locator("#edge-state")).to_have_attribute("data-state", "closed", timeout=6500)
        assert not submissions and not stream_events
        print("PASS busy and unconfirmed startup recover without reopening the browser or starting a task", flush=True)

    def expect_preview():
        steps = page.locator("#desktop-login")
        if not desktop:
            expect(steps).to_be_hidden()
            expect(page.locator("#screen-img")).to_be_visible()
            expect(page.locator("#screen-status")).to_have_text("实时连接")
            return
        page.wait_for_function("typeof window.finishOfflineHandshake === 'function'")
        expect(desktop_fields).to_have_count(0)
        expect(modal.locator('a[href^="vnc:"]')).to_have_count(0)
        expect(proceed).to_be_hidden()
        page.evaluate("window.finishOfflineHandshake()")
        expect(steps).to_be_visible()
        expect(page.locator("#live-viewport")).to_be_hidden()
        expect(desktop_fields).to_have_count(0)
        expect(canvas).to_be_visible()
        expect(page.locator("#screen-status")).to_have_text("桌面已连接")
        assert stream_events == ["open"]

    expect(page.locator("#auto-start")).to_have_text("打开抖音并登录")
    page.click("#auto-start")
    expect(status).to_have_text("抖音未登录")
    expect_preview()
    expect(proceed).to_be_hidden()
    if desktop:
        # Simulate leaving the page without navigating to any external origin.
        page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    else:
        page.click("#close-login")
    page.wait_for_function("() => closing.then(() => true)")
    assert not submissions and stream_events == expected_stream, stream_events
    stream_events.clear()
    print("PASS login before entering any task information", flush=True)

    if desktop:
        # Neither a competing owner nor an unexpected disconnect should leave
        # an actionable desktop or allow a pending task to continue.
        claimed_elsewhere = True
        page.click("#open-login")
        expect(status).to_contain_text("另一窗口")
        expect(desktop_fields).to_have_count(0)
        expect(canvas).to_be_hidden()
        expect(proceed).to_be_hidden()
        assert not stream_events
        claimed_elsewhere = False
        # The platform can already be logged in. The desktop is not connected
        # yet, so the action must remain unavailable until the RFB connect event.
        state = "logged_in"
        page.click("#reconnect")
        expect_preview()
        expect(proceed).to_be_visible()
        current_socket.close()
        expect(canvas).to_be_hidden()
        expect(desktop_fields).to_have_count(0)
        expect(proceed).to_be_hidden()
        expect(page.locator("#reconnect")).to_be_visible()
        state = "login"
        stream_events.clear()
        page.click("#reconnect")
        expect_preview()
        expect(proceed).to_be_hidden()
        page.click("#close-login")
        page.wait_for_function("() => closing.then(() => true)")
        assert stream_events == expected_stream, stream_events
        stream_events.clear()
        print("PASS embedded desktop connects without a password form and reconnects safely", flush=True)

    fill_editor()
    with page.expect_response(base + AUTO):
        page.click("#auto-save")
    assert len(submissions) == 1
    validate(submissions[0], False)
    expect(modal).to_be_hidden()
    expect(page.locator("#task-list")).to_be_visible()
    print("PASS save-only action without login", flush=True)

    page.click("#radar-st-browser")
    fill_editor()
    page.click("#auto-start")
    expect(modal).to_be_visible()
    expect(status).to_be_visible()
    expect(status).to_contain_text(re.compile("扫码|登录"))
    expect_preview()
    expect(guide).to_contain_text("扫码")
    expect(check).to_be_visible()
    expect(proceed).to_be_hidden()
    assert state == "login" and len(submissions) == 1, errors
    intact()
    if desktop and screenshot:
        page.screenshot(path=screenshot, animations="disabled")

    def refresh(name, pattern):
        nonlocal state
        state = name
        with page.expect_response(lambda r: r.url in (base + WINDOW + "status", base + WINDOW + "view")):
            check.click()
        expect(modal).to_be_visible()
        expect(status).to_contain_text(re.compile(pattern))
        expect(guide).to_be_visible()
        expect(guide).to_contain_text(re.compile("请|点击"))
        if state != "logged_in":
            expect(proceed).to_be_hidden()
        intact()
        assert len(submissions) == 1, errors

    for name, pattern in (
        ("unknown", "未知|确认|识别|判断"),
        ("network_error", "网络|连接|异常"),
        ("busy", "忙|稍后|执行"),
        ("login", "扫码|登录"),
        ("verification", "验证"),
        ("logged_in", "已登录|登录成功"),
    ):
        refresh(name, pattern)
    expect(proceed).to_be_visible()
    expect(proceed).to_be_enabled()
    print("PASS login, verification and unavailable states preserve task fields without starting", flush=True)

    can_start = True
    with page.expect_response(base + AUTO):
        proceed.click()
    expect(modal).to_be_hidden()
    expect(page.locator("#task-list")).to_be_visible()
    assert len(submissions) == 2, errors
    validate(submissions[1], True)
    assert stream_events == expected_stream, stream_events
    assert not errors, "\n".join(errors)
    print("PASS explicit continuation submits the original task once after simulated login", flush=True)

    # A paused task may be tried once without resuming its automatic schedule.
    # The login status may change between rendering the card and pressing it.
    can_start = False
    stream_events.clear()
    card = page.locator("#watch-20")
    expect(card.locator('.task-flag[data-state="verification"]')).to_be_visible()
    trial = card.get_by_role("button", name="试跑一次", exact=True)
    expect(trial).to_be_visible()
    expect(card.get_by_role("button", name=re.compile("恢复"))).to_be_visible()
    state = "verification"
    with page.expect_response(base + WINDOW + "status"):
        trial.click()
    expect_preview()
    expect(status).to_contain_text("验证")
    expect(proceed).to_be_hidden()
    assert not run_requests and not watch_requests
    state = "logged_in"
    check.click()
    expect(proceed).to_be_visible()
    expect(proceed).to_contain_text(re.compile("试跑|扫描"))
    assert not run_requests and not watch_requests
    trial_confirmed = True
    with page.expect_response(base + TRIAL) as reply:
        proceed.click()
    assert reply.value.status == 428
    assert reply.value.headers.get("x-collector-state") == "verification"
    expect_preview()
    expect(status).to_contain_text("验证")
    expect(proceed).to_be_hidden()
    # An updated status does not give permission to re-submit or start a watch.
    state = "logged_in"
    check.click()
    expect(status).to_contain_text("已登录")
    page.click("#close-login")
    expect(modal).to_be_hidden()
    page.wait_for_function("() => closing.then(() => true)")
    with page.expect_response(base + TASKS):
        page.locator('#radar-pane-tasks').get_by_role("button", name="刷新", exact=True).click()
    expect(trial).to_be_visible()
    assert run_requests == [("POST", base + TRIAL)], run_requests
    assert not watch_requests and len(submissions) == 2 and not errors, (watch_requests, errors)
    print("PASS verification trial runs once, 428 never enables automatic collection", flush=True)
    state="verification"
    stream_events.clear()
    page.evaluate("checkLogin()")
    card.get_by_role("button",name=re.compile("处理验证|检查并恢复")).first.click()
    expect_preview()
    page.check("#resume-confirmed")
    check.click()
    assert not watch_requests
    state="logged_in"
    with page.expect_request("**/20/watch?enabled=true",timeout=16000):
        check.click()
    expect(modal).to_be_hidden()
    assert len(watch_requests)==1
    print("PASS explicit resume after verification")
    if desktop:
        stream_events.clear()
        page.click("#open-login")
        expect_preview()
        other = page.context.new_page()
        other.goto(base)
        expect(other.locator("#app-view")).to_be_visible()
        other.evaluate("handleLogout()")
        expect(page.locator("#login-view")).to_be_visible()
        expect(canvas).to_have_count(0)
        expect(modal).to_be_hidden()
        assert len(submissions) == 2 and not errors, errors
        print("PASS logout in a second tab closes the first tab's desktop", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop-screenshot")
    screenshot = parser.parse_args().desktop_screenshot
    with local_app() as (base, password), sync_playwright() as play:
        browser = play.chromium.launch(headless=True)
        try:
            page = browser.new_page(
                viewport={"width": 1440, "height": 960}, locale="zh-CN",
                timezone_id="Asia/Shanghai", service_workers="block",
            )
            account = create_account(page.request, base, password)
            exercise(page, base, account)
            page.context.close()
            desktop_context = browser.new_context(
                viewport={"width": 1095, "height": 711}, locale="zh-CN",
                timezone_id="Asia/Shanghai", service_workers="block",
            )
            exercise(desktop_context.new_page(), base, account, desktop=True, screenshot=screenshot)
            desktop_context.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()

