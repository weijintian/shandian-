"""Offline end-to-end checks. Run `python tests/browser_smoke.py [--screenshots DIR]`.

Uses Playwright's Chromium headless shell, real FastAPI endpoints, a random
loopback port and a temporary database. No running instance or credentials.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
OLD_KEYWORD = "天津ktv"
NEW_KEYWORD = "周末体验课"
COMMENT = "今晚两个人体验课多少钱，可以预约吗？"
NOTE = "确认周六下午两点到店"
XHS_SOURCE = "https://www.xiaohongshu.com/explore/000000000000000000000001"
XHS_COMMENT = "周日的瑜伽课还有空位吗？请问如何预约？"


@contextmanager
def local_app():
    with tempfile.TemporaryDirectory(prefix="shenglang-smoke-") as directory, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        db_path = Path(directory) / "test.sqlite"
        password = secrets.token_urlsafe(24)
        os.environ.update(
            APP_ENV="production", APP_HOST="127.0.0.1", APP_PORT=str(port),
            ADMIN_USERNAME="smoke-admin", ADMIN_PASSWORD=password,
            SECRET_KEY=secrets.token_urlsafe(32), DOUYIN_WEBHOOK_TOKEN=secrets.token_urlsafe(24),
            DATABASE_URL=f"sqlite:///{db_path}", LLM_API_KEY="", KLING_API_KEY="",
            DOUYIN_COLLECTOR_URL="", DOUYIN_COLLECTOR_TOKEN="", XHS_WEBHOOK_TOKEN="",
        )
        from backend.database import Base, SessionLocal, engine
        from backend.main import app
        from backend.models import MonitorTask, User
        from backend.routers.radar_leads_router import AutoSource, VideoWatch

        if engine.url.database != str(db_path):
            raise RuntimeError("This script requires an isolated temporary database.")
        Base.metadata.create_all(engine)
        with SessionLocal() as db:
            old = User(username="old-admin", display_name="原管理员", password_hash="unused", role="admin")
            task = MonitorTask(platform="douyin", task_type="keyword", target_value=OLD_KEYWORD,
                               city_filter="成都")
            db.add_all([old, task])
            db.flush()
            db.add(AutoSource(task_id=task.id, mode="browser", owner_id=old.id))
            db.add(VideoWatch(task_id=task.id, next_run=datetime.max, result="等待抖音登录验证，已暂停"))
            db.commit()

        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Local app did not start")
                time.sleep(0.02)
            yield f"http://127.0.0.1:{port}", password
        finally:
            server.should_exit = True
            thread.join(10)
            engine.dispose()


def exercise(page, base, password, screenshots):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def offline(route):
        req = route.request
        if not req.url.startswith(base + "/"):
            return route.abort()
        path = urlsplit(req.url).path
        if (path.startswith("/api/collector/window/") and not path.endswith("/status")
                or path.endswith(("/run", "/watch"))
                or path == "/api/collector/auto" and req.post_data_json.get("enabled") is not False):
            errors.append("Unexpected live collector action: " + path)
            return route.abort()
        route.continue_()

    def response_check(response):
        path = urlsplit(response.url).path
        if path.startswith(("/api/", "/static/")) and response.status >= 400:
            if (path, response.status) != ("/api/store/test-ai", 422):
                errors.append(f"{path} HTTP {response.status}")

    page.context.route("**/*", offline)
    page.on("response", response_check)
    page.set_default_timeout(7000)

    def tab(name):
        page.locator(f'[data-tab="{name}"]').click()
        expect(page.locator(f"#tab-{name}")).to_be_visible()

    def submit(button, path, method="POST", status=200):
        with page.expect_response(lambda r: r.url == base + path and r.request.method == method) as info:
            button.click()
        response = info.value
        assert response.status == status, f"{path} returned {response.status}: {response.text()[:300]}"
        return response.json()

    def capture(name):
        page.evaluate("window.scrollTo(0,0)")
        width, actual = page.evaluate("[window.innerWidth,document.documentElement.scrollWidth]")
        size = "desktop" if width > 800 else "mobile"
        if screenshots:
            page.screenshot(path=screenshots / f"{size}-{name}.png", full_page=True,
                            animations="disabled", style="#toast { visibility: hidden; }")
        if actual > width + 1:
            errors.append(f"{size}-{name}: page width {actual} exceeds viewport {width}")

    page.goto(base)
    page.fill("#login-username", "smoke-admin")
    page.fill("#login-password", password)
    submit(page.locator("#login-view .btn-primary"), "/api/auth/login")
    expect(page.locator("#kpi-cards .kpi-card").first).to_be_visible()
    print("PASS local admin login", flush=True)

    tab("radar")
    tasks = page.locator("#task-list")
    expect(tasks).to_contain_text(OLD_KEYWORD)
    expect(tasks.locator(".task-flag").first).to_have_text("待负责人处理")
    expect(page.locator("#watch-summary")).to_contain_text("待其他负责人处理 1")
    expect(page.locator("#next-action")).to_contain_text("待其他负责人处理")
    capture("before-transfer")
    page.once("dialog", lambda d: d.accept())
    taken = submit(tasks.get_by_role("button", name=re.compile("接管")), "/api/radar/tasks/1/takeover")
    assert taken["state"] == "paused" and not taken["auto"]
    tasks.get_by_role("button", name=re.compile("编辑")).click()
    expect(page.locator("#auto-city")).to_have_value("成都")
    page.fill("#auto-city", "天津")
    edited = submit(page.locator("#auto-save"), "/api/collector/auto")
    assert edited["id"] == 1 and edited["search_query"] == OLD_KEYWORD and not edited["auto"]
    expect(tasks).to_be_visible()
    expect(tasks).not_to_contain_text("成都")
    page.click("#radar-st-browser")
    page.fill("#auto-city", "天津")
    page.fill("#edge-link", NEW_KEYWORD)
    capture("new-task")
    created = submit(page.locator("#auto-save"), "/api/collector/auto")
    assert created["id"] != 1 and created["search_query"] == f"天津 {NEW_KEYWORD}" and not created["auto"]
    expect(tasks).to_contain_text(NEW_KEYWORD)
    expect(tasks).to_contain_text(OLD_KEYWORD)
    capture("tasks")
    print("PASS takeover, paused edit, city and separate task creation", flush=True)

    tab("settings")
    industry = page.locator("#st-industry")
    expect(industry).to_have_value("KTV")
    description = "为上班族和学生提供小班运动课程，可提前预约体验。"
    industry.fill("健身")
    page.fill("#st-description", description)
    submit(page.locator("#store-save"), "/api/store", "PUT")
    page.reload()
    expect(page.locator("#kpi-cards .kpi-card").first).to_be_visible()
    tab("settings")
    expect(industry).to_have_value("健身")
    expect(page.locator("#st-description")).to_have_value(description)
    submit(page.locator("#test-ai"), "/api/store/test-ai", status=422)
    expect(page.locator("#ai-result")).to_contain_text("密钥")
    capture("settings")
    print("PASS industry persistence and missing-key notice", flush=True)

    tab("radar")
    page.click("#radar-st-import")
    page.select_option("#import-platform", "douyin")
    page.fill("#import-url", "https://www.douyin.com/video/1000000000000000000")
    page.fill("#import-text", "体验顾客|" + COMMENT)
    imported = submit(page.locator("#import-submit"), "/api/leads/import")
    assert imported["imported"] == 1
    expect(page.locator("#crm-list-items")).to_contain_text(COMMENT)
    tab("insights")
    customer = page.locator("#tab-insights .sl-person").filter(has_text="体验顾客")
    expect(customer).to_contain_text(COMMENT)
    expect(customer).to_contain_text("A 级")
    expect(page.locator('[data-stage="pending"] strong')).to_have_text("1")
    customer.click()
    detail = page.locator("#crm-detail-panel")
    expect(detail).to_contain_text(COMMENT)
    detail.get_by_role("button", name="我来认领").click()
    expect(detail).to_contain_text("门店管理员")
    page.fill("#detail-note-input", NOTE)
    submit(detail.get_by_role("button", name="保存备注"), "/api/leads/1", "PATCH")
    stage = detail.get_by_role("button", name="已预约", exact=True)
    submit(stage, "/api/leads/1", "PATCH")
    expect(detail.locator(".step-chip.active")).to_have_text("已预约")
    expect(page.locator("#detail-note-input")).to_have_value(NOTE)
    capture("customer")
    tab("insights")
    expect(page.locator('[data-stage="booked"] strong')).to_have_text("1")
    expect(page.locator('[data-stage="pending"] strong')).to_have_text("0")
    expect(page.locator('[aria-label="来源平台"]')).to_contain_text("抖音")
    print("PASS manual Douyin import, board, claim, note and booking", flush=True)

    # Two identical rows, then a retry via a different query string for the same note.
    for batch_size, expected in ((2, (1, 1)), (1, (0, 1))):
        tab("radar")
        page.click("#radar-st-tasks")
        page.get_by_role("button", name="导入小红书", exact=True).click()
        expect(page.locator("#import-platform")).to_have_value("xiaohongshu")
        page.fill("#import-url", f"{XHS_SOURCE}?example={batch_size}")
        page.fill("#import-text", "\n".join(["瑜伽学员|" + XHS_COMMENT] * batch_size))
        if batch_size == 2:
            capture("xiaohongshu-import")
        result = submit(page.locator("#import-submit"), "/api/xiaohongshu/import")
        assert (result["imported"], result["duplicates"]) == expected
        expect(page.locator("#toast")).to_contain_text("跳过重复 1 条")
        expect(page.locator("#filter-platform")).to_have_value("xiaohongshu")
        expect(page.locator("#crm-list-items .crm-row")).to_have_count(1)
        expect(detail).to_contain_text(XHS_COMMENT)
        expect(detail.locator(".badge-platform")).to_have_text("小红书")
        expect(detail.get_by_role("link", name="查看原作品")).to_have_attribute("href", XHS_SOURCE)
    submit(detail.get_by_role("button", name="已回复", exact=True), "/api/leads/2", "PATCH")
    expect(detail.locator(".step-chip.active")).to_have_text("已回复")
    tab("insights")
    xhs_row = page.locator('table[aria-label="来源平台"] tbody tr').filter(has_text="小红书")
    expect(xhs_row.locator('[data-metric="customers"]')).to_have_text("1")
    expect(xhs_row.locator('[data-metric="high"]')).to_have_text("1")
    expect(xhs_row.locator('[data-metric="reached"]')).to_have_text("1")
    expect(page.locator('[data-stage="replied"] strong')).to_have_text("1")
    expect(page.locator('[data-stage="booked"] strong')).to_have_text("1")
    expect(page.locator(".sl-person")).to_have_count(2)
    capture("insights")
    xhs_row.locator('[data-metric="reached"]').click()
    expect(page.locator("#filter-platform")).to_have_value("xiaohongshu")
    expect(page.locator("#filter-status")).to_have_value("reached")
    expect(page.locator("#crm-list-items .crm-row")).to_have_count(1)
    expect(detail).to_contain_text(XHS_COMMENT)
    expect(detail.locator(".step-chip.active")).to_have_text("已回复")
    print("PASS Xiaohongshu import, batch and retry deduplication, CRM and source drill-down", flush=True)

    tab("insights")
    expect(customer).to_be_visible()
    page.set_viewport_size({"width":390,"height":844})
    capture("insights")
    customer.click()
    expect(detail.locator(".step-chip.active")).to_have_text("已预约")
    expect(page.locator("#detail-note-input")).to_have_value(NOTE)
    capture("customer")
    tab("radar")
    page.click("#radar-st-tasks")
    expect(tasks).to_contain_text(NEW_KEYWORD)
    capture("tasks")
    tab("dashboard")
    expect(page.locator(".kpi-value").first).to_have_text("2")
    capture("dashboard")
    page.set_viewport_size({"width":1440,"height":960})
    capture("dashboard")
    assert not errors, "\n".join(errors)
    print("PASS desktop and mobile layouts, dashboard and browser errors", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    dest = parser.parse_args().screenshots
    if dest:
        dest.mkdir(parents=True, exist_ok=True)
    with local_app() as (base, password), sync_playwright() as play:
        browser = play.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width":1440,"height":960}, locale="zh-CN",
                                    timezone_id="Asia/Shanghai", service_workers="block")
            try:
                exercise(page, base, password, dest)
            except Exception:
                if dest and not page.is_closed():
                    page.screenshot(path=dest / "failure.png", full_page=True, animations="disabled")
                raise
        finally:
            browser.close()


if __name__ == "__main__":
    main()
