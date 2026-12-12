"""Shared pytest fixtures for the SV1 server manager tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


DEFAULT_PROPERTIES = {
    "enable-rcon": "true",
    "rcon.port": "25575",
    "rcon.password": "test-pass",
    "level-name": "world",
}


def write_properties(server_dir: Path, props: dict) -> None:
    lines = ["#Minecraft server properties"] + [f"{k}={v}" for k, v in props.items()]
    (server_dir / "server.properties").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def server_dir(tmp_path: Path) -> Path:
    """A minimal fake server folder with a world and server.properties."""
    d = tmp_path / "SV1"
    (d / "world" / "region").mkdir(parents=True)
    (d / "world" / "level.dat").write_bytes(b"level-data")
    (d / "world" / "region" / "r.0.0.mca").write_bytes(b"\x00" * 2048)
    (d / "world" / "session.lock").write_bytes(b"\xe2\x98\x83")
    (d / "logs").mkdir()
    (d / "logs" / "latest.log").write_text("log line\n")
    (d / ".fabric").mkdir()
    (d / ".fabric" / "x.jar").write_bytes(b"jar")
    (d / "config" / "logs").mkdir(parents=True)
    (d / "config" / "logs" / "keep.json").write_text("{}")
    (d / "mods").mkdir()
    (d / "mods" / "a.jar").write_bytes(b"mod" * 100)
    write_properties(d, DEFAULT_PROPERTIES)
    return d


@pytest.fixture
def config_factory(tmp_path: Path, server_dir: Path):
    """Write a config.json into a temp manager folder and return its path."""

    def make(**overrides) -> Path:
        manager = tmp_path / "manager"
        manager.mkdir(exist_ok=True)
        data = {
            "server_dir": str(server_dir),
            "java_path": sys.executable,
            "java_args": ["-Xms1G", "-Xmx2G", "-jar", "server.jar", "nogui"],
            "backups_dir": str(tmp_path / "backups"),
            "rcon_password": "",
        }
        data.update(overrides)
        p = manager / "config.json"
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return p

    return make


# ---------------------------------------------------------------------------
# Helpers for tests that run the fake server process (tests/fake_server.py)
# ---------------------------------------------------------------------------
FAKE_SERVER = Path(__file__).resolve().parent / "fake_server.py"


def free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_for(pred, timeout: float = 10.0, poll=None, interval: float = 0.1) -> bool:
    """Call poll() (e.g. controller.poll) repeatedly until pred() is true."""
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if poll:
            poll()
        if pred():
            return True
        time.sleep(interval)
    return False


@pytest.fixture
def fake_env(config_factory, server_dir):
    """Build (cfg, controller-factory) for a fake server; kills leftovers at the end."""
    import psutil
    import server_manager as sm

    pids: list = []

    def make_cfg(fake_args=(), **overrides):
        port = overrides.pop("rcon_port", None) or free_port()
        args = [str(FAKE_SERVER), "--port", str(port), "--password", "test-pass", *fake_args]
        cfg = sm.load_config(config_factory(
            java_args=args, rcon_port=port,
            process_names=[Path(sys.executable).name],
            **overrides))
        return cfg

    def make_controller(cfg, gate=None):
        events = sm.EventBus()
        rcon = sm.RconClient(cfg.rcon_host, cfg.rcon_port, cfg.rcon_password, 2.0)
        ctl = sm.ServerController(cfg, rcon, events, gate=gate)
        ctl.PING_EVERY_S = 0.3  # faster readiness checks in tests
        orig_start = ctl.start

        def start():
            orig_start()
            pids.append(ctl.pid)
        ctl.start = start
        return ctl, events, rcon

    yield make_cfg, make_controller
    for pid in pids:
        try:
            psutil.Process(pid).kill()
        except Exception:
            pass


@pytest.fixture(autouse=True)
def _collect_tk_garbage_on_main_thread():
    """Free each test's leftover tkinter objects on the MAIN thread.

    Without this, Python's garbage collector may run later inside a worker or
    engine-loop thread of another test. Freeing a tkinter Variable there waits
    ~1 s for a main loop that no longer runs, and freeing a whole Tk app there
    aborts Python (Tcl_AsyncDelete)."""
    yield
    import gc
    gc.collect()
