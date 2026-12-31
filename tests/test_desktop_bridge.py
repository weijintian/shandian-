"""Exercise the localhost desktop bridge using only synthetic bytes and a private socket."""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

for key in ("SECRET_KEY", "ADMIN_PASSWORD", "DOUYIN_WEBHOOK_TOKEN"):
    os.environ.setdefault(key, "test-only-desktop")

from backend.auth import create_access_token
from backend import desktop as desktop_module
from backend.desktop import Desktop
from backend.embedded import Display
from backend.models import User
from backend.routers import live_preview as live

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Unix desktop transport")
WS = "ws://127.0.0.1:18123/api/collector/live"
ORIGIN = "http://127.0.0.1:18123"


@pytest.fixture()
def bridge(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    User.__table__.create(engine)
    session = sessionmaker(bind=engine)
    monkeypatch.setattr(live, "SessionLocal", session)
    monkeypatch.setenv("COLLECTOR_DESKTOP_UID", "1")
    tokens = {}
    with session() as db:
        for uid, role in ((1, "admin"), (2, "admin"), (3, "staff")):
            name = f"local-{uid}"
            db.add(User(id=uid, username=name, display_name=name, role=role, password_hash="unused"))
            tokens[uid] = create_access_token(uid, name, role)
        db.commit()

    app = FastAPI()
    app.include_router(live.router)
    state = SimpleNamespace(host="127.0.0.1")
    # Starlette 0.41's in-process test transport always supplies 'testclient'.
    async def loopback(scope, receive, send):
        if scope["type"] == "websocket":
            scope = dict(scope, client=(state.host, 12345))
        await app(scope, receive, send)

    # Keep file names short for macOS Unix sockets.
    with tempfile.TemporaryDirectory(dir="/tmp") as root, socket.socket(socket.AF_UNIX) as listener:
        desktop = Desktop(Path(root))
        desktop.directory.mkdir(mode=0o700)
        runtime=desktop.directory/"test-runtime"
        runtime.mkdir(mode=0o700)
        desktop.runtime=SimpleNamespace(name=str(runtime))
        state.provisions = []
        def provision(cmd, *, input, stdout, **kwargs):
            assert cmd == ["/usr/bin/tigervncpasswd", "-f"]
            assert len(input)==9 and input.endswith(b"\n")
            assert os.fstat(stdout.fileno()).st_mode & 0o777 == 0o600
            state.provisions.append(input.strip().decode("ascii"))
            os.write(stdout.fileno(),b"syntheti")
        monkeypatch.setattr(desktop_module,"subprocess", SimpleNamespace(run=provision,DEVNULL=-3))
        path = desktop.directory / "view.sock"
        listener.bind(str(path))
        path.chmod(0o600)
        listener.listen()
        listener.settimeout(1.5)
        process = Mock(pid=os.getpid())
        process.poll.return_value = None
        desktop.process = process
        screen = Display()
        screen.owner = 1
        screen.desktop = desktop
        screen.page = Mock()
        screen.page.is_closed.return_value = False
        screen.context = Mock()
        screen.context.pages = [screen.page]
        monkeypatch.setattr(live, "display", screen)

        with TestClient(loopback, base_url=ORIGIN) as client:
            @contextmanager
            def viewer(uid=1, *, origin=ORIGIN, binary=True, protocols=None, **extra):
                if binary and protocols is None:
                    protocols=["binary","workbench.v13"]
                with client.websocket_connect(WS, headers={"origin": origin}, subprotocols=protocols) as ws:
                    body = {"token": tokens[uid], **extra}
                    if binary:
                        body["desktop"] = True
                    ws.send_json(body)
                    yield ws
            state.viewer = viewer
            state.screen = screen
            state.socket = listener
            state.path = path
            state.sessions = session
            state.process = process
            yield state
    engine.dispose()


def closed(ws):
    event = ws.receive()
    assert event["type"] == "websocket.close"


def denied(ws):
    assert set(ws.receive_json()) == {"error"}
    closed(ws)


def assert_no_socket(bridge):
    assert not bridge.provisions
    bridge.socket.settimeout(.035)
    with pytest.raises(socket.timeout):
        bridge.socket.accept()


def test_byte_stream_exclusive_and_release(bridge):
    with bridge.viewer() as ws:
        assert ws.accepted_subprotocol == "binary"
        response=ws.receive_json()
        assert response == {"desktop": True,"ticket":bridge.provisions[0]}
        assert bridge.screen.preview_active
        with bridge.socket.accept()[0] as peer:
            peer.settimeout(1)
            payload = bytes(range(256)) * 512
            peer.sendall(payload)
            received = bytearray()
            while len(received) < len(payload):
                received.extend(ws.receive_bytes())
            assert bytes(received) == payload
            ws.send_bytes(b"\x00\xfe\x13")
            assert peer.recv(3) == b"\x00\xfe\x13"
            with bridge.viewer() as other:
                denied(other)
            assert len(bridge.provisions)==1
            assert bridge.screen.preview_active
            ws.send_text("end")
            closed(ws)
            assert peer.recv(1) == b""
    assert not bridge.screen.preview_active
    assert not bridge.screen.desktop.viewer_file.exists()
    bridge.screen.page.screenshot.assert_not_called()


def test_v12_viewer_requires_workbench_refresh(bridge):
    with bridge.viewer(protocols=["binary"]) as ws:
        assert "刷新" in ws.receive_json()["error"]
        closed(ws)
    assert_no_socket(bridge)


def test_short_lived_ticket_does_not_close_viewer_or_reuse_old_file(bridge, monkeypatch):
    monkeypatch.setattr(live,"TICKET_LIFETIME",.08)
    path=bridge.screen.desktop.viewer_file
    old=bridge.path.parent/"password"
    old.write_bytes(b"unchanged")
    for _ in range(2):
        with bridge.viewer() as ws:
            response=ws.receive_json()
            assert response == {"desktop": True,"ticket":bridge.provisions[-1]}
            with bridge.socket.accept()[0] as peer:
                deadline=time.monotonic()+1.5
                while path.exists() and time.monotonic()<deadline:
                    time.sleep(.01)
                assert not path.exists() and old.read_bytes()==b"unchanged"
                peer.sendall(b"still connected")
                assert ws.receive_bytes()==b"still connected"
                ws.send_text("end")
                closed(ws)
    assert len(set(bridge.provisions))==2


def test_provision_failure_blocks_desktop_and_cleans_up(bridge,monkeypatch):
    monkeypatch.setattr(desktop_module.subprocess,"run",Mock(side_effect=OSError("test only")))
    with bridge.viewer() as ws:
        denied(ws)
    assert_no_socket(bridge)
    assert not bridge.screen.preview_active
    assert not any(bridge.screen.desktop.viewer_file.parent.iterdir())


def test_legacy_lease_never_connects(bridge):
    with bridge.viewer(binary=False) as ws:
        assert ws.accepted_subprotocol is None
        assert ws.receive_json() == {"desktop": True}
        assert bridge.screen.preview_active
        assert_no_socket(bridge)
        ws.send_text("end")
        closed(ws)
    assert not bridge.screen.preview_active


@pytest.mark.parametrize("uid", [2, 3])
def test_only_assigned_admin(bridge, uid):
    with bridge.viewer(uid) as ws:
        denied(ws)
    assert_no_socket(bridge)


@pytest.mark.parametrize("external", [True, False])
def test_loopback_and_origin_required(bridge, external):
    if external:
        bridge.host = "192.0.2.1"
    with pytest.raises(WebSocketDisconnect):
        with bridge.viewer(origin=ORIGIN if external else "http://localhost:18123"):
            pytest.fail("Wrong origin or remote client accepted")
    assert_no_socket(bridge)


@pytest.mark.parametrize("extra", [
    {"host": "ignored.invalid"}, {"path": "/tmp/not-a-display"}, {"token": "invalid"},
])
def test_no_destination_override_or_invalid_token(bridge, extra):
    with bridge.viewer(**extra) as ws:
        denied(ws)
    assert_no_socket(bridge)


@pytest.mark.parametrize("problem", ["socket_mode", "folder_mode", "runtime_mode", "symlink", "owner", "process", "uid"])
def test_invalid_desktop_rejected_before_handshake(bridge, problem, monkeypatch):
    if problem == "socket_mode":
        bridge.path.chmod(0o666)
    elif problem == "folder_mode":
        bridge.path.parent.chmod(0o755)
    elif problem == "runtime_mode":
        bridge.screen.desktop.viewer_file.parent.chmod(0o755)
    elif problem == "symlink":
        target = bridge.path.with_name("target.sock")
        bridge.path.rename(target)
        bridge.path.symlink_to(target)
    elif problem == "owner":
        bridge.screen.owner = 2
    elif problem == "process":
        bridge.process.poll.return_value = 1
    elif problem == "uid":
        actual = os.geteuid()
        monkeypatch.setattr(os, "geteuid", lambda: actual + 1)
    with bridge.viewer() as ws:
        denied(ws)
    assert not bridge.screen.preview_active
    assert_no_socket(bridge)


@pytest.mark.parametrize("interrupt", ["peer", "disabled", "demoted", "ownership", "process", "invalid_text", "client"])
def test_early_disconnect_and_revocation(bridge, interrupt, monkeypatch):
    monkeypatch.setattr(live, "AUTH_INTERVAL", .08)
    with bridge.viewer() as ws:
        assert ws.receive_json()["desktop"] is True
        with bridge.socket.accept()[0] as peer:
            peer.settimeout(1.5)
            if interrupt == "peer":
                peer.shutdown(socket.SHUT_WR)
            elif interrupt in ("disabled","demoted"):
                with bridge.sessions() as db:
                    if interrupt=="disabled":
                        db.get(User, 1).is_active = False
                    else:
                        db.get(User, 1).role="staff"
                    db.commit()
            elif interrupt == "ownership":
                bridge.screen.owner = 2
            elif interrupt == "process":
                bridge.process.poll.return_value = 0
            elif interrupt == "invalid_text":
                ws.send_text("not an accepted control message")
            elif interrupt == "client":
                ws.close()
            assert peer.recv(1) == b""
            closed(ws)
    assert not bridge.screen.preview_active
    assert not bridge.screen.desktop.viewer_file.exists()
