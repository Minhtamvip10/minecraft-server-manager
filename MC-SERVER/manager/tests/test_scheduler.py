"""Task 6 tests: scheduler (shutdown and command timers)."""
from __future__ import annotations

import pytest

import server_manager as sm
from fakes import RecordingRcon, StubController

S = sm.ServerState


@pytest.fixture
def env(config_factory):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir)
    rcon = RecordingRcon()
    events = sm.EventBus()
    clock = [1000.0]
    sched = sm.Scheduler(cfg, ctl, rcon, events,
                         run_async=lambda fn, *a, **k: fn(*a),
                         clock=lambda: clock[0])
    return sched, ctl, rcon, events, clock


def _says(rcon):
    return [c for c in rcon.sent if c.startswith("say ")]


def test_parse_minutes():
    assert sm.parse_minutes("30") == 30
    assert sm.parse_minutes(" 5 ") == 5
    assert sm.parse_minutes("1440") == 1440
    for bad in ("0", "1441", "abc", "1.5", "", "9999", "-3"):
        with pytest.raises(ValueError) as exc:
            sm.parse_minutes(bad)
        assert "1 to 1440" in str(exc.value)


def test_only_one_shutdown_timer(env):
    sched, *_ = env
    sched.add_shutdown(10)
    with pytest.raises(sm.ManagerError) as exc:
        sched.add_shutdown(5)
    assert "already" in str(exc.value)
    assert len(sched.timers()) == 1


def test_blocked_and_empty_commands_rejected(env):
    sched, *_ = env
    for cmd in ("stop", "/save-off", "  "):
        with pytest.raises(sm.ManagerError):
            sched.add_command(5, cmd)
    assert sched.timers() == []


def test_max_command_timers(env):
    sched, *_ = env
    for i in range(10):
        sched.add_command(5, f"say {i}")
    with pytest.raises(sm.ManagerError):
        sched.add_command(5, "say 11")
    sched.add_shutdown(5)  # the shutdown timer does not count toward the 10


def test_requires_running(env):
    sched, ctl, *_ = env
    ctl.state = S.STOPPED
    with pytest.raises(sm.ManagerError):
        sched.add_shutdown(5)
    with pytest.raises(sm.ManagerError):
        sched.add_command(5, "say hi")


def test_shutdown_warnings_sent_once_each(env):
    sched, ctl, rcon, events, clock = env
    t = sched.add_shutdown(11)
    start = clock[0]
    for remaining in (650, 600, 599, 300, 200, 60, 59, 30, 29, 10, 9):
        clock[0] = start + 660 - remaining
        sched.tick()
        sched.tick()
    assert _says(rcon) == [
        "say [Server] Shutting down in 10 minutes",
        "say [Server] Shutting down in 5 minutes",
        "say [Server] Shutting down in 1 minute",
        "say [Server] Shutting down in 30 seconds",
        "say [Server] Shutting down in 10 seconds",
    ]
    assert ctl.stop_calls == 0
    assert sched.timers()[0].id == t.id


def test_short_timer_skips_larger_warnings(env):
    sched, ctl, rcon, events, clock = env
    sched.add_shutdown(2)
    for step in range(0, 121, 1):
        clock[0] = 1000.0 + step
        sched.tick()
    assert _says(rcon) == [
        "say [Server] Shutting down in 1 minute",
        "say [Server] Shutting down in 30 seconds",
        "say [Server] Shutting down in 10 seconds",
    ]


def test_shutdown_fires_graceful_stop_once(env):
    sched, ctl, rcon, events, clock = env
    sched.add_shutdown(1)
    clock[0] += 60
    sched.tick()
    sched.tick()
    assert ctl.stop_calls == 1
    assert sched.timers() == []


def test_command_fires_once_and_reports_reply(env):
    sched, ctl, rcon, events, clock = env
    sched.add_command(1, "say hi")
    clock[0] += 59
    sched.tick()
    assert "say hi" not in rcon.sent
    clock[0] += 1
    sched.tick()
    sched.tick()
    assert rcon.sent.count("say hi") == 1
    assert any("ok:say hi" in e.message for e in events.drain() if e.kind == "info")
    assert sched.timers() == []


def test_command_not_sent_if_not_running(env):
    sched, ctl, rcon, events, clock = env
    sched.add_command(1, "say hi")
    ctl.state = S.STARTING
    clock[0] += 60
    sched.tick()
    assert "say hi" not in rcon.sent
    assert any(e.kind == "error" and "say hi" in e.message for e in events.drain())
    assert sched.timers() == []


def test_command_rcon_failure_is_reported(env):
    sched, ctl, rcon, events, clock = env
    sched.add_command(1, "say hi")
    rcon.up = False
    clock[0] += 60
    sched.tick()
    assert any(e.kind == "error" and "say hi" in e.message for e in events.drain())


def test_cancel_all_on_server_stop(env):
    sched, ctl, rcon, events, clock = env
    sched.add_shutdown(30)
    sched.add_command(5, "say hi")
    events.drain()
    sched.on_server_transition(S.RUNNING, S.FAILED, False)
    assert sched.timers() == []
    msgs = [e.message for e in events.drain() if e.kind == "info"]
    assert any("cancelled" in m and "say hi" in m for m in msgs)


def test_cancel_and_change(env):
    sched, ctl, rcon, events, clock = env
    t = sched.add_shutdown(11)
    clock[0] += 300  # 6 minutes left; the 10-minute warning was due
    sched.tick()
    assert len(_says(rcon)) == 1
    sched.change(t.id, 20)
    assert sched.remaining(sched.timers()[0]) == pytest.approx(1200)
    clock[0] += 600  # 10 minutes left again -> warned again after the change
    sched.tick()
    assert _says(rcon)[-1] == "say [Server] Shutting down in 10 minutes"
    c = sched.add_command(5, "say x")
    sched.cancel(c.id)
    assert [x.action for x in sched.timers()] == ["shutdown"]
    with pytest.raises(sm.ManagerError):
        sched.cancel(9999)


# ----- start-server timer ------------------------------------------------------------
class _Gate:
    """Stand-in for the backup system's copy flags."""
    def __init__(self):
        self.copying = False

    def copy_in_progress(self):
        return self.copying

    def copy_is_offline(self):
        return True


def test_start_timer_can_be_added_while_stopped_and_only_one(env):
    sched, ctl, *_ = env
    ctl.state = S.STOPPED
    t = sched.add_start(5)
    assert t.action == "start" and t.describe() == "Start server"
    with pytest.raises(sm.ManagerError) as exc:
        sched.add_start(10)
    assert "already" in str(exc.value)
    assert len(sched.timers()) == 1


def test_start_timer_fires_start_when_stopped(env):
    sched, ctl, rcon, events, clock = env
    ctl.state = S.STOPPED
    sched.add_start(5)
    clock[0] += 299
    sched.tick()
    assert ctl.start_calls == 0
    clock[0] += 1
    sched.tick()
    assert ctl.start_calls == 1
    assert sched.timers() == []
    sched.tick()
    assert ctl.start_calls == 1


def test_start_timer_survives_server_stop(env):
    sched, ctl, *_ = env
    sched.add_shutdown(10)
    sched.add_command(5, "say hi")
    sched.add_start(15)
    ctl.state = S.STOPPED
    sched.on_server_transition(S.STOPPING, S.STOPPED, True)
    assert [t.action for t in sched.timers()] == ["start"]


def test_start_timer_does_nothing_if_server_already_running(env):
    sched, ctl, rcon, events, clock = env
    sched.add_start(5)
    clock[0] += 300
    sched.tick()
    assert ctl.start_calls == 0
    assert sched.timers() == []
    assert any("already running" in e.message for e in events.drain())


def test_start_timer_waits_while_server_is_stopping(env):
    sched, ctl, rcon, events, clock = env
    sched.add_start(5)
    ctl.state = S.STOPPING
    clock[0] += 300
    sched.tick()
    assert ctl.start_calls == 0
    [t] = sched.timers()
    assert "waiting" in t.describe()
    ctl.state = S.STOPPED
    sched.tick()
    assert ctl.start_calls == 1
    assert sched.timers() == []


def test_start_timer_waits_for_offline_backup_copy(env):
    sched, ctl, rcon, events, clock = env
    ctl.gate = _Gate()
    ctl.gate.copying = True
    ctl.state = S.STOPPED
    sched.add_start(1)
    clock[0] += 60
    sched.tick()
    sched.tick()
    assert ctl.start_calls == 0
    assert len(sched.timers()) == 1
    ctl.gate.copying = False
    sched.tick()
    assert ctl.start_calls == 1


def test_start_timer_must_come_after_shutdown_timer(env):
    sched, ctl, *_ = env
    sched.add_shutdown(10)
    with pytest.raises(sm.ManagerError) as exc:
        sched.add_start(10)
    assert "after the shutdown" in str(exc.value)
    t = sched.add_start(15)
    shutdown = [x for x in sched.timers() if x.action == "shutdown"][0]
    with pytest.raises(sm.ManagerError):
        sched.change(shutdown.id, 20)
    with pytest.raises(sm.ManagerError):
        sched.change(t.id, 5)
    sched.change(t.id, 30)


def test_start_timer_can_be_changed_while_stopped(env):
    sched, ctl, rcon, events, clock = env
    ctl.state = S.STOPPED
    t = sched.add_start(5)
    sched.change(t.id, 20)
    assert sched.remaining(sched.timers()[0]) == 20 * 60
