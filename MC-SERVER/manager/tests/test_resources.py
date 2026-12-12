"""Task 7 tests: CPU/RAM monitor, usage.csv and alerts."""
from __future__ import annotations

import csv
import os
from collections import namedtuple

import psutil
import pytest

import server_manager as sm
from fakes import RecordingRcon, StubController

S = sm.ServerState
GB = 1 << 30
VM = namedtuple("VM", "total available used percent")


@pytest.fixture
def env(config_factory):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.STOPPED, cfg.manager_dir)
    rcon = RecordingRcon(replies={"list": "There are 2 of a max of 10 players online: a, b"})
    events = sm.EventBus()
    clock = [0.0]
    mon = sm.ResourceMonitor(cfg, ctl, rcon, events, cfg.manager_dir / "usage.csv",
                             clock=lambda: clock[0])
    return mon, ctl, rcon, events, clock


def test_sample_without_server(env):
    mon, *_ = env
    s = mon.sample()
    assert s.java_cpu is None and s.java_ram is None
    assert s.pc_ram_total > 0 and 0 < s.pc_ram_used <= s.pc_ram_total


def test_sample_with_process(env):
    mon, ctl, *_ = env
    ctl.state = S.RUNNING
    ctl.pid = os.getpid()
    s = mon.sample()
    assert s.java_ram and s.java_ram > 0
    assert s.java_cpu is not None and s.java_cpu >= 0


def test_history_and_latest(env):
    mon, ctl, rcon, events, clock = env
    mon.tick()
    clock[0] = 2
    mon.tick()
    assert len(mon.history) == 2 and mon.latest is mon.history[-1]
    assert mon.history.maxlen == 900  # 30 minutes at one sample per 2 s


def test_csv_rows_every_interval_with_header(env):
    mon, ctl, rcon, events, clock = env
    ctl.state = S.RUNNING
    ctl.pid = os.getpid()
    for t in (0, 60, 300):
        clock[0] = t
        mon.tick()
    rows = list(csv.reader(open(mon.csv_path, newline="")))
    assert rows[0] == ["time", "state", "java_cpu_pct", "java_ram_gb",
                       "pc_ram_used_gb", "pc_ram_total_gb", "players"]
    assert len(rows) == 3
    assert rows[1][1] == "RUNNING" and rows[1][6] == "2"
    assert rcon.sent.count("list") == 2  # only when a row is written


def test_csv_players_blank_when_stopped_or_rcon_fails(env):
    mon, ctl, rcon, events, clock = env
    mon.tick()  # STOPPED: no RCON call
    assert rcon.sent == []
    ctl.state = S.RUNNING
    rcon.up = False
    clock[0] = 300
    mon.tick()
    rows = list(csv.reader(open(mon.csv_path, newline="")))
    assert rows[1][6] == "" and rows[2][6] == ""


def test_csv_rotates_at_5mb(env):
    mon, ctl, rcon, events, clock = env
    mon.csv_path.write_text("x" * (5 * 1024 * 1024 + 10))
    mon.tick()
    old = mon.csv_path.with_name("usage.csv.1")
    assert old.exists() and old.stat().st_size > 5 * 1024 * 1024
    assert len(mon.csv_path.read_text().splitlines()) == 2


def test_parse_player_count():
    assert sm.parse_player_count("There are 3 of a max of 10 players online: a, b, c") == 3
    assert sm.parse_player_count("nope") is None


def test_low_ram_alert_needs_60s(env, monkeypatch):
    mon, ctl, rcon, events, clock = env
    monkeypatch.setattr(psutil, "virtual_memory", lambda: VM(16 * GB, GB // 2, 15 * GB, 97.0))
    events.drain()

    def warns():
        return [e for e in events.drain() if e.kind == "warn"]
    for t in (0, 30):
        clock[0] = t
        mon.tick()
    assert warns() == []
    clock[0] = 61
    mon.tick()
    w = warns()
    assert len(w) == 1 and "RAM" in w[0].message
    clock[0] = 120
    mon.tick()
    assert warns() == []


def test_low_ram_alert_resets_when_ram_recovers(env, monkeypatch):
    mon, ctl, rcon, events, clock = env
    vm = [VM(16 * GB, GB // 2, 15 * GB, 97.0)]
    monkeypatch.setattr(psutil, "virtual_memory", lambda: vm[0])
    clock[0] = 0
    mon.tick()
    vm[0] = VM(16 * GB, 8 * GB, 8 * GB, 50.0)
    clock[0] = 30
    mon.tick()
    vm[0] = VM(16 * GB, GB // 2, 15 * GB, 97.0)
    clock[0] = 61
    mon.tick()
    assert [e for e in events.drain() if e.kind == "warn"] == []


def test_java_ram_alert(env, monkeypatch):
    mon, ctl, rcon, events, clock = env
    monkeypatch.setattr(psutil, "virtual_memory", lambda: VM(16 * GB, 4 * GB, 12 * GB, 75.0))
    monkeypatch.setattr(mon, "_java_numbers", lambda: (10.0, int(15.5 * GB)))
    mon.tick()
    w = [e for e in events.drain() if e.kind == "warn"]
    assert len(w) == 1 and "Java" in w[0].message


def test_usage_row_does_not_wait_for_busy_rcon(config_factory, tmp_path):
    import time as _t
    from fakes import StubController
    cfg = sm.load_config(config_factory())

    class BusyRcon:
        def __init__(self):
            self.lock_timeouts = []

        def command(self, cmd, timeout=None, lock_timeout=None):
            self.lock_timeouts.append(lock_timeout)
            raise sm.RconError("RCON is busy with another command right now.")
    rcon = BusyRcon()
    mon = sm.ResourceMonitor(cfg, StubController(sm.ServerState.RUNNING), rcon, sm.EventBus(),
                             tmp_path / "usage.csv")
    t0 = _t.monotonic()
    mon._write_row(mon.sample())
    assert _t.monotonic() - t0 < 2
    assert rcon.lock_timeouts and rcon.lock_timeouts[0] is not None
    assert (tmp_path / "usage.csv").read_text().splitlines()[-1].endswith(",")
