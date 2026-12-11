"""Task 2 tests: RCON client."""
from __future__ import annotations

import socket
import time

import pytest

import server_manager as sm
from fakes import FakeRconServer


@pytest.fixture
def fake():
    srv = FakeRconServer(password="good").start()
    yield srv
    srv.close()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_command_roundtrip(fake):
    client = sm.RconClient("127.0.0.1", fake.port, "good", 2.0)
    assert client.ping() is True
    assert fake.received == ["list"]
    assert client.command("say hi") == "ok:say hi"


def test_wrong_password_raises_auth_error(fake):
    client = sm.RconClient("127.0.0.1", fake.port, "bad-pass-123", 2.0)
    with pytest.raises(sm.RconAuthError) as exc:
        client.command("list")
    assert "password rejected" in str(exc.value)
    assert "bad-pass-123" not in str(exc.value)
    assert client.ping() is False


def test_connection_refused_raises_rcon_error():
    client = sm.RconClient("127.0.0.1", _free_port(), "x", 1.0)
    t0 = time.monotonic()
    with pytest.raises(sm.RconError):
        client.command("list")
    assert time.monotonic() - t0 < 2
    assert client.ping() is False


def test_timeout_raises_rcon_error():
    srv = FakeRconServer(password="good", handler=lambda cmd: None).start()
    try:
        client = sm.RconClient("127.0.0.1", srv.port, "good", 1.0)
        t0 = time.monotonic()
        with pytest.raises(sm.RconError):
            client.command("list")
        assert time.monotonic() - t0 < 3
    finally:
        srv.close()


def test_command_timeout_override_is_used():
    srv = FakeRconServer(password="good", handler=lambda cmd: None).start()
    try:
        client = sm.RconClient("127.0.0.1", srv.port, "good", 10.0)
        t0 = time.monotonic()
        with pytest.raises(sm.RconError):
            client.command("save-all flush", timeout=0.5)
        assert time.monotonic() - t0 < 2
    finally:
        srv.close()


def test_is_blocked_command():
    for cmd in ("stop", "/STOP", " save-off ", "save-on", "Stop now"):
        assert sm.is_blocked_command(cmd), cmd
    for cmd in ("say stop", "list", "stopsound @a", ""):
        assert not sm.is_blocked_command(cmd), cmd


def test_last_ok_tracks_result(fake):
    client = sm.RconClient("127.0.0.1", fake.port, "good", 2.0)
    assert client.last_ok is None
    client.ping()
    assert client.last_ok is True
    fake.close()
    client.ping()
    assert client.last_ok is False


def test_blocked_inside_execute_run():
    assert sm.is_blocked_command("execute run save-off")
    assert sm.is_blocked_command("/execute as @a run stop")
    assert not sm.is_blocked_command("execute run say stop")


def test_command_gives_up_when_rcon_is_busy(fake):
    client = sm.RconClient("127.0.0.1", fake.port, "good", 2.0)
    client._lock.acquire()  # another command is running (e.g. a long save-all flush)
    try:
        t0 = time.monotonic()
        with pytest.raises(sm.RconError) as exc:
            client.command("save-on", lock_timeout=0.2)
        assert time.monotonic() - t0 < 1.0
        assert "busy" in str(exc.value)
    finally:
        client._lock.release()
    assert "save-on" not in fake.received
    assert client.command("list", lock_timeout=0.2) is not None
