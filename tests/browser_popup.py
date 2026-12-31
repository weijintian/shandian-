"""Offline regression for desktop focus and delayed tabs. Run python tests/browser_popup.py.

All collector navigations are fulfilled by browser_stream's in-memory test page.
No external resources, service credentials or persistent profiles are used.
"""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright

from browser_smoke import local_app
from browser_stream import CHROMIUM_ARGS, offline_display, wait_for_color


def check_desktop_focus():
    """Headless Chromium emulates focus. Simulate actual desktop visibility flags."""
    from backend.embedded import Display
    from backend.routers import collector

    def tab(state, status, url="https://www.douyin.com/"):
        page = Mock(url=url)
        page.is_closed.return_value = False
        page.visible_state = state
        page.query_selector_all.return_value = []
        page.evaluate.side_effect = lambda expression: (
            page.visible_state if "document.visibilityState" in expression else status
        )
        return page

    previous = tab(0, "logged_in")
    visible = tab(2, "login")
    display = Display()
    display.desktop = object()
    display.owner = 7
    display.page = previous
    display.context = SimpleNamespace(browser=SimpleNamespace(is_connected=lambda:True),
                                      pages=[previous, visible])
    with patch.object(collector, "display", display):
        assert display.current(7) == previous
        previous.evaluate.assert_not_called()
        assert collector.current_state(7) == "login"
        assert display.page == visible
        previous.evaluate.assert_called_once()
        previous.visible_state, visible.visible_state = 2, 1
        assert collector.current_state(7) == "logged_in"
        assert display.page == previous
        visible.visible_state = 2
        assert collector.current_state(7) == "unknown"  # ambiguous foreground
        display.attention = visible
        assert collector.current_state(7) == "login"
        assert collector.run("view",7,"")["login_state"] == "login"
        display.attention = previous
        assert collector.current_state(7) == "unknown"  # never trust a background positive
        display.attention = None
        previous.visible_state, visible.visible_state = 0, 0
        assert collector.current_state(7) == "unknown"
        visible.visible_state = 1
        assert collector.current_state(7) == "login"
        visible.url = "https://unrelated.invalid/"
        assert collector.current_state(7) == "unknown"
        visible.url = "https://cdn.douyin.com/"
        visible.evaluate.side_effect = lambda expr: 2 if "document.visibilityState" in expr else "logged_in"
        assert collector.current_state(7) == "unknown"
        for page in display.context.pages:
            page.bring_to_front.assert_not_called()
            page.goto.assert_not_called()
    print("PASS desktop focus, hidden tabs, ambiguous visibility, untrusted origins and event pump", flush=True)


def check_popup_isolation(display):
    """Run on the collector thread. Only a matching top-level commit can take focus."""
    source = display.page
    owner = display.owner

    def blank_tab():
        with source.expect_popup(timeout=3000) as opened:
            source.evaluate("() => { window.open('about:blank'); }")
        child = opened.value
        assert child.url == "about:blank" and display.page == source
        return child

    child = blank_tab()
    try:
        # Even an allowed navigation in an iframe cannot change the selected page.
        child.set_content('<iframe src="https://www.douyin.com/subframe"></iframe>')
        assert display.page == source
        child.goto("https://unrelated.invalid/not-allowed")
        assert display.page == source
    finally:
        child.close()

    child = blank_tab()
    try:
        display.owner = owner + 1
        child.goto("https://www.douyin.com/owner-changed")
        assert display.page == source
    finally:
        display.owner = owner
        child.close()

    child = blank_tab()
    alternate = display.context.new_page()
    try:
        alternate.goto("https://www.douyin.com/alternate")
        display.page = alternate
        child.goto("https://www.douyin.com/opener-changed")
        assert display.page == alternate
    finally:
        display.page = source
        child.close()
        alternate.close()

    with source.expect_popup(timeout=3000) as opened:
        source.evaluate("() => { window.open('/direct'); }")
    direct = opened.value
    direct.wait_for_load_state()
    assert display.page == direct
    display.page = source
    direct.close()


def exercise(page, base, password):
    from backend.routers.collector import display, worker

    def prepare():
        display.context.on("page", display.popup)
        check_popup_isolation(display)
        display.page.evaluate("""() => {
            document.querySelector('#button').onclick = () => {
                window.child = window.open('about:blank');
                document.querySelector('#box').style.background = '#00cb20';
            };
        }""")

    def advance():
        source = display.page
        assert display.preview_active and source.url == "https://www.douyin.com/"
        child = display.context.pages[-1]
        assert child != source and child.url == "about:blank"
        source.evaluate("() => { window.child.location = '/delayed'; }")
        child.wait_for_url("**/delayed", timeout=3500)
        assert display.page == child and display.preview_active
        child.evaluate("document.querySelector('#box').style.background = '#f22616'")

    page.context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
    page.set_default_timeout(7000)
    page.goto(base)
    page.fill("#login-username", "smoke-admin")
    page.fill("#login-password", password)
    with page.expect_response(base + "/api/auth/login") as login:
        page.click("#login-view .btn-primary")
    expect(page.locator("#kpi-cards .kpi-card").first).to_be_visible()
    with offline_display(login.value.json()["user"]["id"]):
        worker.submit(prepare).result(timeout=12)
        print("PASS direct popup, disallowed host, subframe, changed owner and changed opener", flush=True)
        page.click('[data-tab="radar"]')
        page.click("#radar-st-browser")
        with page.expect_websocket() as stream:
            page.click("#open-login")
        wait_for_color(page, (260, 260), 2)
        bounds = page.locator("#screen-img").bounding_box()
        page.mouse.click(bounds["x"] + bounds["width"] * 480 / 1280,
                         bounds["y"] + bounds["height"] * 300 / 800)
        # The original page remains visible and interactive while the child is blank.
        wait_for_color(page, (260, 260), 1)
        assert not stream.value.is_closed()
        worker.submit(advance).result(timeout=6)
        wait_for_color(page, (260, 260), 0)
        assert not stream.value.is_closed()
        print("PASS original live socket shows source until permitted target commits, then child", flush=True)
        with stream.value.expect_event("close", timeout=5000):
            page.click("#close-login")


def main():
    with local_app() as (base, password), sync_playwright() as play:
        check_desktop_focus()
        browser = play.chromium.launch(args=CHROMIUM_ARGS)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000},
                                    locale="zh-CN", service_workers="block")
            exercise(page, base, password)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
