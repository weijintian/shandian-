"""An optional, single-owner display for a visible Chrome window on Linux.

The authenticated workbench grants a temporary VNC credential for one
exclusive connection. The desktop itself only listens on a Unix socket.
"""
import asyncio
import os
from pathlib import Path
import secrets
import socket
import stat
import struct
import subprocess
import tempfile
import time

from fastapi import HTTPException


def for_owner(uid):
    return bool(uid) and os.environ.get("COLLECTOR_DESKTOP_UID", "") == str(uid)


class Desktop:
    def __init__(self, data_dir: Path):
        self.directory=data_dir/"private-display"
        self.process=None
        self.runtime=None

    @property
    def viewer_file(self):
        if self.runtime is None:
            raise ConnectionError("No active display")
        return Path(self.runtime.name) / "viewer"

    def issue_ticket(self, process):
        """Called on the browser worker only while the owner's lease is held."""
        if not process or self.process is not process or process.poll() is not None:
            raise ConnectionError("Desktop unavailable")
        self._socket_identity()
        path = self.viewer_file
        directory = path.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
                or directory.st_mode & 0o077):
            raise PermissionError("Invalid display runtime")
        # VncAuth uses eight characters. Let TigerVNC provision its own format.
        ticket = secrets.token_urlsafe(6)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            pending = Path(tmp.name)
            try:
                subprocess.run(
                    ["/usr/bin/tigervncpasswd", "-f"], input=(ticket + "\n").encode("ascii"),
                    stdout=tmp, stderr=subprocess.DEVNULL, check=True, timeout=3,
                    env={"PATH": "/usr/bin:/bin"},
                )
                if os.fstat(tmp.fileno()).st_size != 8:
                    raise OSError("Invalid display credential")
                os.replace(pending, path)
            finally:
                pending.unlink(missing_ok=True)
        return ticket

    def _socket_identity(self):
        folder = self.directory.lstat()
        endpoint = (self.directory / "view.sock").lstat()
        if (not stat.S_ISDIR(folder.st_mode) or not stat.S_ISSOCK(endpoint.st_mode)
                or folder.st_uid != os.geteuid() or endpoint.st_uid != os.geteuid()
                or folder.st_mode & 0o077 or stat.S_IMODE(endpoint.st_mode) != 0o600):
            raise PermissionError("Invalid private display socket")
        return endpoint.st_dev, endpoint.st_ino

    async def connect_viewer(self, process):
        """Open only our live private display. Never accept an endpoint from the client."""
        if not process or self.process is not process or process.poll() is not None:
            raise ConnectionError("Desktop unavailable")
        identity = self._socket_identity()
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(self.directory / "view.sock")), timeout=3,
        )
        try:
            if (identity != self._socket_identity() or self.process is not process
                    or process.poll() is not None):
                raise ConnectionError("Desktop changed")
            # On the Linux deployment, verify the listener is the server we
            # started, even if a different socket appeared at the same path.
            if hasattr(socket, "SO_PEERCRED"):
                peer = writer.get_extra_info("socket")
                raw = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
                pid, uid, _ = struct.unpack("iII", raw)
                if pid != process.pid or uid != os.geteuid():
                    raise PermissionError("Unexpected display peer")
            return reader, writer
        except BaseException:
            writer.close()
            raise

    def start(self):
        folder=self.directory
        endpoint=folder/"view.sock"
        try:
            st=folder.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode & 0o077:
                raise PermissionError("Invalid display provision")
            if endpoint.is_symlink() or (endpoint.exists() and not endpoint.is_socket()):
                raise PermissionError("Invalid socket path")
            self.runtime=tempfile.TemporaryDirectory(dir=folder)
            auth=Path(self.runtime.name)/"authority"
            auth.touch(mode=0o600)
            name=f":{200+secrets.randbelow(700)}"
            env={k:v for k,v in os.environ.items() if k in (
                "HOME","PATH","LANG","LC_ALL","TMPDIR","XDG_CACHE_HOME","XDG_CONFIG_HOME",
            )}
            env.update(DISPLAY=name,XAUTHORITY=str(auth))
            subprocess.run(["/usr/bin/xauth","-q","-f",str(auth)],env=env,
                           input=f"add {name} . {secrets.token_hex(16)}\n".encode(),
                           check=True,timeout=4,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if auth.stat().st_size==0:
                raise RuntimeError("Missing X authority")
            self.process=subprocess.Popen([
                "/usr/bin/Xtigervnc",name,"-geometry","1280x920","-depth","24",
                "-desktop","Shenglang Chrome","-auth",str(auth),"-nolisten","tcp",
                "-rfbport","-1","-rfbunixpath",str(endpoint),"-rfbunixmode","0600",
                "-SecurityTypes","VncAuth","-PasswordFile",str(self.viewer_file),
                "-NeverShared=1","-DisconnectClients=0","-AcceptSetDesktopSize=0",
                "-AcceptCutText=0","-SendCutText=0","-SendPrimary=0","-SetPrimary=0",
                "-noclipboard","-noreset",
            ],env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(100):
                if self.process.poll() is not None:
                    break
                if endpoint.is_socket() and not (endpoint.stat().st_mode & 0o077):
                    self._socket_identity()
                    probe=subprocess.run(["/usr/bin/xdpyinfo"],env=env,timeout=2,
                                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    if probe.returncode==0:
                        return env
                time.sleep(.05)
            raise RuntimeError("Desktop did not start")
        except Exception as exc:
            self.stop()
            raise HTTPException(503,"独立 Chrome 显示服务未就绪，请检查本机连接和桌面配置。") from exc

    def stop(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3)
            self.process=None
        if self.runtime is not None:
            self.runtime.cleanup()
            self.runtime=None
