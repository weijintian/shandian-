"""Run python tests/browser_events.py to check preview event dispatch offline.

A temporary loopback page issues timed fetches after a normal button click.
The test does not poll Playwright while awaiting these requests: doing so
would itself dispatch pending route handlers and hide the regression.
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from unittest.mock import patch

import httpx
from playwright.sync_api import Error, sync_playwright
from websockets.sync.client import connect

from browser_smoke import local_app
from browser_stream import CHROMIUM_ARGS


DOCUMENT = b"""<!doctype html><meta charset="utf-8">
<button style="position:fixed;inset:0;background:#2266ee">Local test</button>
<script>
window.results = {};
async function load(stage) {
    const started = performance.now();
    try {
        const response = await fetch('/' + stage, {signal: AbortSignal.timeout(250)});
        const text = await response.text();
        results[stage] = [text, Math.round(performance.now() - started)];
        await fetch('/done-' + stage);
    } catch (e) {
        results[stage] = [e.name, Math.round(performance.now() - started)];
    }
}
document.querySelector('button').onclick = () => {
    if (results.idle) {
        fetch('/unavailable');
        return;
    }
    setTimeout(() => load('backpressure'), 50);
    setTimeout(() => load('idle'), 1450);
};
</script>"""


@contextmanager
def fixture_server():
    paths = []
    done = {name: threading.Event() for name in ("backpressure", "idle")}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            self.send_response(503 if self.path=="/unavailable" else 200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(DOCUMENT if self.path == "/" else b"ok")
            for name in done:
                if self.path == "/done-" + name:
                    done[name].set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/", paths, done
        finally:
            server.shutdown()
            thread.join(3)


def exercise(base, password, origin, paths, done):
    from backend.embedded import display, restrict
    from backend.routers import live_preview
    from backend.routers.collector import worker

    with httpx.Client(base_url=base, trust_env=False) as client:
        login = client.post("/api/auth/login", json={"username": "smoke-admin", "password": password})
        login.raise_for_status()
        account = login.json()

    def setup():
        display.pw = sync_playwright().start()
        browser = display.pw.chromium.launch(args=CHROMIUM_ARGS)
        ctx = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
        display.context = ctx
        display.owner = account["user"]["id"]
        display.page = ctx.new_page()
        display.page.goto(origin)
        # Attach the unmodified production interception policy after bootstrapping
        # the local document. Never remove it while measuring async requests.
        ctx.route("**/*", restrict)
        other = ctx.new_page()
        try:
            other.goto(origin + "forbidden", timeout=2500)
        except Error as exc:
            assert "ERR_FAILED" in str(exc) or "ERR_ABORTED" in str(exc), str(exc)
        else:
            raise AssertionError("Unapproved top-level navigation was not blocked")
        finally:
            other.close()
        assert "/forbidden" not in paths
        print("PASS original top-level navigation restriction remains in effect", flush=True)

    def get_results():
        return worker.submit(lambda: display.page.evaluate("window.results")).result(timeout=4)

    # Only the preview's page identity check is substituted, accepting exactly
    # this synthetic document. embedded.restrict keeps its real allowlist.
    with patch.object(live_preview, "allowed", lambda url: url == origin):
        try:
            worker.submit(setup).result(timeout=15)
            url = base.replace("http://", "ws://") + "/api/collector/live"
            with connect(url, origin=base, proxy=None, close_timeout=3) as socket:
                socket.send(json.dumps({"token": account["access_token"]}))
                version = json.loads(socket.recv(timeout=5))["page"]
                for _ in range(2):
                    assert isinstance(socket.recv(timeout=5), bytes)
                # Deliberately withhold both frame acknowledgments. The browser
                # must continue servicing requests even with the JPEG queue full.
                socket.send(json.dumps({"kind": "click", "x": 100, "y": 90,
                                        "page": version, "receipt": 1}))
                receipt = json.loads(socket.recv(timeout=4))
                assert receipt == {"receipt": 1, "applied": True}, receipt
                assert done["backpressure"].wait(.95), get_results()
                socket.send("ack")
                socket.send("ack")
                # Resume normal image acknowledgments, without further input.
                deadline = time.monotonic() + 4
                while not done["idle"].is_set() and time.monotonic() < deadline:
                    try:
                        event = socket.recv(timeout=.1)
                    except TimeoutError:
                        continue
                    if isinstance(event, bytes):
                        socket.send("ack")
                assert done["idle"].is_set(), get_results()
                results = get_results()
                for name in done:
                    assert paths.count("/" + name) == 1, paths
                    state, duration = results[name]
                    assert state == "ok", results
                    print(f"PASS {name} async fetch in {duration}ms", flush=True)
                socket.send(json.dumps({"kind": "click", "x": 100, "y": 90,
                                        "page": version, "receipt": 2}))
                messages=[]
                deadline=time.monotonic()+4
                while len(messages)<2 and time.monotonic()<deadline:
                    event=socket.recv(timeout=4)
                    if isinstance(event,bytes):
                        socket.send("ack")
                    else:
                        messages.append(json.loads(event))
                assert messages==[{"receipt":2,"applied":True},{"forReceipt":2,"warning":"http"}],messages
                assert paths.count("/unavailable")==1
                print("PASS click delivered and page HTTP error reported separately, no retry",flush=True)
                socket.send("end")
        finally:
            worker.submit(display.stop).result(timeout=8)


if __name__ == "__main__":
    with local_app() as credentials, fixture_server() as fixture:
        exercise(*credentials, *fixture)
