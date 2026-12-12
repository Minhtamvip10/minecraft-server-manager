"""Task 3 tests: server process controller."""
from __future__ import annotations

import os
import time

import psutil
import pytest

import server_manager as sm
from conftest import wait_for

S = sm.ServerState


def _start_running(fake_env, fake_args=(), **over):
    make_cfg, make_controller = fake_env
    cfg = make_cfg(fake_args, **over)
    ctl, events, rcon = make_controller(cfg)
    ctl.start()
    assert ctl.state is S.STARTING
    assert wait_for(lambda: ctl.state is S.RUNNING, 10, ctl.poll), ctl.state
    return cfg, ctl, events, rcon


def _record(ctl):
    seen = []
    ctl.add_listener(lambda old, new, clean: seen.append((old, new, clean)))
    return seen


def test_start_reaches_running(fake_env):
    cfg, ctl, events, _ = _start_running(fake_env)
    assert ctl.pid and psutil.pid_exists(ctl.pid)
    assert (cfg.manager_dir / sm.STATE_FILE_NAME).exists()
    assert ctl.running_since is not None


def test_start_refused_when_running(fake_env):
    _, ctl, _, _ = _start_running(fake_env)
    with pytest.raises(sm.ManagerError) as exc:
        ctl.start()
    assert "already running" in str(exc.value)


def test_reattach_from_new_controller(fake_env):
    make_cfg, make_controller = fake_env
    cfg, ctl, _, rcon = _start_running(fake_env)
    ctl2, _, rcon2 = make_controller(cfg)
    det, pid = sm.detect_running_server(cfg, rcon2, ctl2.state_file)
    assert det is sm.Detect.FOUND and pid == ctl.pid
    with pytest.raises(sm.ManagerError):
        ctl2.start()
    assert ctl2.attach_existing() is True
    assert wait_for(lambda: ctl2.state is S.RUNNING, 10, ctl2.poll)
    assert ctl2.pid == ctl.pid
    seen = _record(ctl2)
    ctl2.request_graceful_stop()
    assert wait_for(lambda: ctl2.state is S.STOPPED, 10, ctl2.poll), ctl2.state
    assert seen[-1] == (S.STOPPING, S.STOPPED, True)


def test_graceful_stop_clean(fake_env):
    cfg, ctl, _, _ = _start_running(fake_env)
    seen = _record(ctl)
    ctl.request_graceful_stop()
    assert wait_for(lambda: ctl.state is S.STOPPED, 10, ctl.poll)
    assert seen == [(S.RUNNING, S.STOPPING, False), (S.STOPPING, S.STOPPED, True)]
    assert not (cfg.manager_dir / sm.STATE_FILE_NAME).exists()


def test_crash_is_failed(fake_env):
    _, ctl, events, _ = _start_running(fake_env, ["--crash-after", "2"])
    seen = _record(ctl)
    assert wait_for(lambda: ctl.state is S.FAILED, 10, ctl.poll)
    assert seen[-1] == (S.RUNNING, S.FAILED, False)
    assert any(e.kind == "error" for e in events.drain())


def test_console_stop_is_clean(fake_env):
    _, ctl, _, _ = _start_running(fake_env, ["--exit-after", "2", "--code", "0"])
    seen = _record(ctl)
    assert wait_for(lambda: ctl.state is S.STOPPED, 10, ctl.poll)
    assert seen[-1] == (S.RUNNING, S.STOPPED, True)


def test_console_stop_with_crash_report_is_failed(fake_env, server_dir):
    _, ctl, _, _ = _start_running(
        fake_env, ["--exit-after", "2", "--code", "0", "--write-crash-report", str(server_dir)])
    assert wait_for(lambda: ctl.state is S.FAILED, 10, ctl.poll)


def test_slow_stop_times_out_without_kill(fake_env):
    _, ctl, events, _ = _start_running(fake_env, ["--slow-stop"], stop_timeout_s=2)
    events.drain()
    ctl.request_graceful_stop()
    assert ctl.state is S.STOPPING
    end = time.monotonic() + 4
    while time.monotonic() < end:
        ctl.poll()
        time.sleep(0.2)
    assert ctl.state is S.STOPPING
    assert psutil.pid_exists(ctl.pid)
    warns = [e for e in events.drain() if e.kind == "warn"]
    assert len(warns) == 1 and "Nothing was killed" in warns[0].message
    ctl.force_kill("KILL")


def test_force_kill_requires_KILL(fake_env):
    _, ctl, _, _ = _start_running(fake_env)
    pid = ctl.pid
    seen = _record(ctl)
    with pytest.raises(sm.ManagerError):
        ctl.force_kill("kill")
    assert psutil.pid_exists(pid) and ctl.state is S.RUNNING
    ctl.force_kill("KILL")
    assert ctl.state is S.STOPPED
    assert seen[-1] == (S.RUNNING, S.STOPPED, False)
    assert wait_for(lambda: not psutil.pid_exists(pid) or
                    psutil.Process(pid).status() == psutil.STATUS_ZOMBIE, 5)


class _BusyGate:
    def copy_in_progress(self):
        return True

    def copy_is_offline(self):
        return True

    def wait_copy_done(self, timeout):
        return False


def test_start_blocked_during_offline_copy(fake_env):
    make_cfg, make_controller = fake_env
    ctl, _, _ = make_controller(make_cfg(), gate=_BusyGate())
    with pytest.raises(sm.ManagerError) as exc:
        ctl.start()
    assert "backup" in str(exc.value).lower()
    assert ctl.state is S.STOPPED


def test_detect_unknown_on_access_denied(fake_env, monkeypatch):
    make_cfg, make_controller = fake_env
    cfg = make_cfg()
    _, _, rcon = make_controller(cfg)

    class Hidden:
        pid = 424242
        info = {"pid": 424242, "name": cfg.process_names[0]}

        def cwd(self):
            raise psutil.AccessDenied(424242)

        def cmdline(self):
            raise psutil.AccessDenied(424242)

    monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: iter([Hidden()]))
    det, pid = sm.detect_running_server(cfg, rcon, cfg.manager_dir / sm.STATE_FILE_NAME)
    assert det is sm.Detect.UNKNOWN and pid is None


def test_detect_none_when_nothing_runs(fake_env):
    make_cfg, make_controller = fake_env
    cfg = make_cfg()
    _, _, rcon = make_controller(cfg)
    assert sm.detect_running_server(cfg, rcon, cfg.manager_dir / sm.STATE_FILE_NAME) == (
        sm.Detect.NONE, None)


def test_stop_rcon_failure_stays_running(fake_env):
    make_cfg, make_controller = fake_env
    cfg, ctl, _, _ = _start_running(fake_env)
    # Point the controller's RCON at a dead port to simulate RCON failure.
    from conftest import free_port
    ctl.rcon = sm.RconClient("127.0.0.1", free_port(), "test-pass", 1.0)
    with pytest.raises(sm.ManagerError) as exc:
        ctl.request_graceful_stop()
    assert "nothing was killed" in str(exc.value).lower()
    assert ctl.state is S.RUNNING and psutil.pid_exists(ctl.pid)


# ----- final-review regression tests -------------------------------------------
def test_reattach_non_child_console_stop_is_clean(fake_env, server_dir):
    """Re-attached (not our child) server stopped from its own console -> clean."""
    import subprocess
    import sys
    from conftest import FAKE_SERVER
    make_cfg, make_controller = fake_env
    cfg = make_cfg()
    port = cfg.rcon_port
    out = subprocess.run(
        ["sh", "-c", f"'{sys.executable}' '{FAKE_SERVER}' --port {port} --password test-pass "
                     f"--exit-after 4 --code 0 >/dev/null 2>&1 & echo $!"],
        cwd=str(server_dir), capture_output=True, text=True, check=True)
    pid = int(out.stdout.strip())
    try:
        ctl, events, _ = make_controller(cfg)
        assert wait_for(lambda: ctl.attach_existing() or ctl.pid == pid, 5)
        seen = _record(ctl)
        assert wait_for(lambda: ctl.state is S.RUNNING, 5, ctl.poll)
        assert wait_for(lambda: ctl.state in (S.STOPPED, S.FAILED), 10, ctl.poll)
        assert ctl.state is S.STOPPED, [e.message for e in events.drain()]
        assert seen[-1] == (S.RUNNING, S.STOPPED, True)
    finally:
        try:
            psutil.Process(pid).kill()
        except psutil.Error:
            pass


def test_wrong_password_reported_while_starting(fake_env):
    make_cfg, make_controller = fake_env
    cfg = make_cfg(["--password", "other-pass"])
    ctl, events, rcon = make_controller(cfg)
    ctl.start()
    end = time.monotonic() + 2
    while time.monotonic() < end:
        ctl.poll()
        time.sleep(0.2)
    errors = [e.message for e in events.drain() if e.kind == "error"]
    assert sum("password rejected" in m for m in errors) == 1, errors
    assert ctl.state is S.STARTING
    assert rcon.auth_failed is True
    ctl.force_kill("KILL")


def test_crash_during_requested_stop_is_failed(fake_env, server_dir):
    _, ctl, events, _ = _start_running(
        fake_env, ["--slow-stop", "--crash-after", "3", "--write-crash-report", str(server_dir)])
    seen = _record(ctl)
    ctl.request_graceful_stop()
    assert wait_for(lambda: ctl.state in (S.STOPPED, S.FAILED), 10, ctl.poll)
    assert ctl.state is S.FAILED
    assert seen[-1][2] is False


# ---------------------------------------------------------------------------
# Portable package: refuse Start when a port is already taken
# ---------------------------------------------------------------------------
def test_port_listening_sees_a_real_listener():
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        assert sm.port_listening(port) is True
    finally:
        srv.close()
    assert sm.port_listening(port) is False


def _clash(cfg, props, taken):
    seen_hosts = []

    def listening(port, host="127.0.0.1", timeout=0.5):
        seen_hosts.append(host)
        return port in taken
    return sm.port_clash_problem(cfg, props, listening), seen_hosts


def test_clash_game_port_named_in_message(fake_env):
    cfg = fake_env[0]()
    msg, _ = _clash(cfg, {"server-port": "25570"}, {25570})
    assert "25570" in msg and "server-port" in msg and "already in use" in msg


def test_clash_default_game_port_is_25565(fake_env):
    cfg = fake_env[0]()
    msg, _ = _clash(cfg, {}, {25565})
    assert "25565" in msg


def test_clash_rcon_port_checked_only_when_rcon_enabled(fake_env):
    cfg = fake_env[0]()
    msg, _ = _clash(cfg, {"enable-rcon": "true"}, {cfg.rcon_port})
    assert "rcon.port" in msg and str(cfg.rcon_port) in msg
    assert _clash(cfg, {"enable-rcon": "false"}, {cfg.rcon_port})[0] is None
    assert _clash(cfg, {}, {cfg.rcon_port})[0] is None


def test_clash_uses_server_ip_and_survives_bad_port(fake_env):
    cfg = fake_env[0]()
    _, hosts = _clash(cfg, {"server-ip": "192.168.1.5"}, set())
    assert hosts[0] == "192.168.1.5"
    msg, _ = _clash(cfg, {"server-port": "abc"}, {25565})
    assert "25565" in msg


def test_no_clash_when_nothing_listens(fake_env):
    cfg = fake_env[0]()
    assert _clash(cfg, {"enable-rcon": "true", "server-port": "25570"}, set())[0] is None


def test_start_refused_when_game_port_in_use(fake_env, monkeypatch):
    make_cfg, make_controller = fake_env
    cfg = make_cfg()
    ctl, _, _ = make_controller(cfg)
    monkeypatch.setattr(sm, "port_listening", lambda port, host="127.0.0.1", timeout=0.5: port == 25565)
    with pytest.raises(sm.ManagerError) as exc:
        ctl.start()
    assert "already in use" in str(exc.value)
    assert ctl.pid is None and ctl.state is S.STOPPED


def test_start_refused_rcon_answers_without_process_mentions_own_port(fake_env, monkeypatch):
    make_cfg, make_controller = fake_env
    ctl, _, _ = make_controller(make_cfg())
    monkeypatch.setattr(sm, "detect_running_server", lambda *a, **k: (sm.Detect.FOUND, None))
    with pytest.raises(sm.ManagerError) as exc:
        ctl.start()
    assert "its own rcon.port" in str(exc.value)


# ---------------------------------------------------------------------------
# Review fixes
# ---------------------------------------------------------------------------
def test_state_file_of_another_servers_folder_is_not_adopted(fake_env, tmp_path):
    """A copied package must not attach to the ORIGINAL package's running server."""
    import dataclasses
    cfg, ctl, _, rcon = _start_running(fake_env)
    other = tmp_path / "copy-of-package" / "SV" / "SV1"
    other.mkdir(parents=True)
    cfg2 = dataclasses.replace(cfg, server_dir=other)
    det, pid = sm.detect_running_server(cfg2, rcon, ctl.state_file, use_rcon=False)
    assert det is not sm.Detect.FOUND and pid is None
    # the real folder still finds it
    det, pid = sm.detect_running_server(cfg, rcon, ctl.state_file, use_rcon=False)
    assert det is sm.Detect.FOUND and pid == ctl.pid


def test_start_finds_java_installed_after_the_manager_opened(fake_env, monkeypatch):
    import shutil
    import sys
    from pathlib import Path
    monkeypatch.delenv("JAVA_HOME", raising=False)
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(sm, "common_java_locations", lambda: [])
    make_cfg, make_controller = fake_env
    cfg = make_cfg(java_path="java")
    assert cfg.java_path == Path("java")
    ctl, _, _ = make_controller(cfg)
    with pytest.raises(sm.ManagerError) as exc:
        ctl.start()
    assert "Java was not found" in str(exc.value)
    monkeypatch.setattr(sm, "common_java_locations", lambda: [Path(sys.executable)])
    ctl.start()  # no restart of the manager needed
    assert ctl.state is S.STARTING and cfg.java_path == Path(sys.executable)


# ---------------------------------------------------------------------------
# The server window's X button is locked while the server runs
# ---------------------------------------------------------------------------
class _LockRecorder:
    def __init__(self, succeed=True):
        self.calls, self.succeed = [], succeed

    def __call__(self, pid):
        self.calls.append(pid)
        return self.succeed


def test_server_window_close_is_locked_once_after_start(fake_env, monkeypatch):
    rec = _LockRecorder()
    monkeypatch.setattr(sm, "lock_console_close", rec)
    cfg, ctl, events, rcon = _start_running(fake_env)
    for _ in range(3):
        ctl.poll()
    assert rec.calls == [ctl.pid]
    assert any("X button" in e.message for e in events.drain())
    ctl.request_graceful_stop()
    assert wait_for(lambda: ctl.state is S.STOPPED, 15, ctl.poll)
    ctl.poll()
    assert rec.calls == [rec.calls[0]]


def test_server_window_lock_is_retried_then_given_up(fake_env, monkeypatch):
    rec = _LockRecorder(succeed=False)
    monkeypatch.setattr(sm, "lock_console_close", rec)
    cfg, ctl, events, rcon = _start_running(fake_env)
    for _ in range(sm.ServerController.LOCK_CLOSE_TRIES + 5):
        ctl.poll()
    assert len(rec.calls) == sm.ServerController.LOCK_CLOSE_TRIES
    assert not any("X button" in e.message for e in events.drain())
    ctl.request_graceful_stop()
    assert wait_for(lambda: ctl.state is S.STOPPED, 15, ctl.poll)


def test_reattached_server_window_is_locked(fake_env, monkeypatch):
    rec = _LockRecorder()
    monkeypatch.setattr(sm, "lock_console_close", rec)
    make_cfg, make_controller = fake_env
    cfg, ctl, events, rcon = _start_running(fake_env)
    ctl2, _, _ = make_controller(cfg)
    assert ctl2.attach_existing()
    ctl2.poll()
    assert rec.calls.count(ctl.pid) == 2  # once for each controller
    ctl.request_graceful_stop()
    assert wait_for(lambda: ctl.state is S.STOPPED, 15, ctl.poll)


def test_server_window_lock_can_be_turned_off(fake_env, monkeypatch):
    rec = _LockRecorder()
    monkeypatch.setattr(sm, "lock_console_close", rec)
    monkeypatch.setattr(sm, "LOCK_SERVER_WINDOW_CLOSE", False)
    cfg, ctl, events, rcon = _start_running(fake_env)
    ctl.poll()
    assert rec.calls == []
    ctl.request_graceful_stop()
    assert wait_for(lambda: ctl.state is S.STOPPED, 15, ctl.poll)


def test_lock_console_close_does_nothing_off_windows():
    assert sm.lock_console_close(os.getpid()) is False
