"""Test doubles: a fake Minecraft RCON server and small stubs."""
from __future__ import annotations

import socket
import struct
import threading
from typing import Callable, Optional

CLOSE = object()  # handler return value: drop the connection without replying

AUTH, EXEC, RESPONSE = 3, 2, 0


def _pack(req_id: int, ptype: int, payload: bytes) -> bytes:
    body = struct.pack("<ii", req_id, ptype) + payload + b"\x00\x00"
    return struct.pack("<i", len(body)) + body


def _recv_exact(conn: socket.socket, n: int) -> Optional[bytes]:
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def default_handler(cmd: str):
    if cmd == "list":
        return "There are 0 of a max of 10 players online:"
    if cmd.startswith("save-all"):
        return "Saving the game (this may take a moment!)Saved the game"
    if cmd == "save-off":
        return "Automatic saving is now disabled"
    if cmd == "save-on":
        return "Automatic saving is now enabled"
    return f"ok:{cmd}"


class FakeRconServer:
    """A tiny Source-RCON server speaking the same packets as Minecraft."""

    def __init__(self, password: str = "test-pass",
                 handler: Callable[[str], object] = default_handler,
                 port: int = 0, host: str = "127.0.0.1"):
        self.password = password
        self.handler = handler
        self.received: list[str] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, port))
        self.port = self._sock.getsockname()[1]
        self._conns: list[socket.socket] = []
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> "FakeRconServer":
        self._sock.listen(8)
        self._thread.start()
        return self

    def close(self) -> None:
        self._closed.set()
        try:
            # shutdown() first: on Linux a plain close() does not wake a thread
            # blocked in accept(), and the port would keep accepting.
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass
        for c in list(self._conns):
            try:
                c.close()
            except OSError:
                pass

    def _accept_loop(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            self._conns.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        authed = False
        try:
            while True:
                head = _recv_exact(conn, 4)
                if head is None:
                    return
                (length,) = struct.unpack("<i", head)
                body = _recv_exact(conn, length)
                if body is None:
                    return
                req_id, ptype = struct.unpack("<ii", body[:8])
                payload = body[8:-2].decode("utf-8", errors="replace")
                if ptype == AUTH:
                    authed = payload == self.password
                    conn.sendall(_pack(req_id if authed else -1, 2, b""))
                    continue
                if not authed:
                    return
                self.received.append(payload)
                reply = self.handler(payload)
                if reply is CLOSE:
                    conn.close()
                    return
                if reply is None:  # simulate a server that never answers
                    self._closed.wait(30)
                    return
                conn.sendall(_pack(req_id, RESPONSE, str(reply).encode("utf-8")))
        except OSError:
            return
        finally:
            try:
                conn.close()
            except OSError:
                pass


class StubController:
    """Minimal stand-in for ServerController (state is set directly by tests)."""

    def __init__(self, state, manager_dir=None, running_since=None, pid=None):
        import threading
        from pathlib import Path
        self.state = state
        self.lock = threading.RLock()
        self.state_file = Path(manager_dir or ".") / "server_state.json"
        self.running_since = running_since
        self.pid = pid
        self.stop_requested = False
        self.listeners = []
        self.stop_calls = 0
        self.start_calls = 0
        self.kill_calls = []

    def add_listener(self, fn):
        self.listeners.append(fn)

    def request_graceful_stop(self):
        self.stop_calls += 1

    def start(self):
        self.start_calls += 1

    def force_kill(self, confirm):
        self.kill_calls.append(confirm)

    def uptime_s(self):
        return None

    def poll(self, now=None):
        pass


class RecordingRcon:
    """Stand-in for RconClient that records commands.

    up=False makes every command fail with RconError (server unreachable).
    """

    def __init__(self, up=True, replies=None):
        self.up = up
        self.replies = replies or {}
        self.sent = []
        self.last_ok = None

    def command(self, cmd, timeout=None, lock_timeout=None):
        import server_manager as sm
        self.sent.append(cmd)
        if not self.up:
            self.last_ok = False
            raise sm.RconError("RCON failed (test)")
        self.last_ok = True
        return self.replies.get(cmd, default_handler(cmd))

    def ping(self):
        try:
            self.command("list")
            return True
        except Exception:
            return False
