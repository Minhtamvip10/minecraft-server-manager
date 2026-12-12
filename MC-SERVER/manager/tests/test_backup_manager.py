"""Task 5 tests: BackupManager (online/offline backups, triggers, safety)."""
from __future__ import annotations

import json
import threading
import time

import pytest

import server_manager as sm
from conftest import wait_for
from fakes import FakeRconServer, RecordingRcon, StubController

S = sm.ServerState


def _received(server_dir):
    p = server_dir / "fake_rcon_received.txt"
    return p.read_text().splitlines() if p.exists() else []


def _subsequence(needle, hay):
    it = iter(hay)
    return all(any(x == y for y in it) for x in needle)


@pytest.fixture
def running(fake_env):
    """A RUNNING fake server with a BackupManager wired like the Engine does."""
    def make(fake_args=(), **over):
        make_cfg, make_controller = fake_env
        cfg = make_cfg(fake_args, **over)
        ctl, events, rcon = make_controller(cfg)
        bm = sm.BackupManager(cfg, ctl, rcon, events)
        ctl.gate = bm
        ctl.add_listener(bm.on_server_transition)
        ctl.start()
        assert wait_for(lambda: ctl.state is S.RUNNING, 10, ctl.poll)
        return cfg, ctl, bm, events
    return make


def _stopped(fake_env):
    make_cfg, make_controller = fake_env
    cfg = make_cfg()
    ctl, events, _ = make_controller(cfg)
    rcon = RecordingRcon(up=False)
    bm = sm.BackupManager(cfg, ctl, rcon, events)
    ctl.gate = bm
    return cfg, ctl, bm, events, rcon


def _finals(cfg):
    return [b.name for b in sm.list_backups(cfg.backups_dir, cfg.backup_zip_name)]


def test_online_backup_command_order(running, server_dir):
    cfg, ctl, bm, events = running()
    info = bm.run_backup("manual")
    got = _received(server_dir)
    assert _subsequence(["save-off", "save-all flush", "save-on"], got), got
    backups = sm.list_backups(cfg.backups_dir, cfg.backup_zip_name)
    assert len(backups) == 1 and backups[0].name == info.name
    data = json.loads((backups[0].path / sm.BACKUP_INFO_NAME).read_text())
    assert data["verified"] is True and data["mode"] == "online" and data["trigger"] == "manual"
    assert (backups[0].path / "server-backup.zip").exists()
    assert not bm.copy_phase.is_set()
    assert bm.last_success is not None and bm.last_error is None
    assert not list(cfg.backups_dir.glob(".tmp-*"))


def test_save_on_sent_when_copy_fails(running, server_dir, monkeypatch):
    cfg, ctl, bm, events = running()

    def boom(*a, **k):
        raise sm.BackupError("Could not copy mods/a.jar: locked")
    monkeypatch.setattr(sm, "snapshot_copy", boom)
    with pytest.raises(sm.BackupError):
        bm.run_backup("manual")
    got = _received(server_dir)
    assert got[-1] == "save-on", got
    assert _finals(cfg) == []
    assert not list(cfg.backups_dir.glob(".tmp-*"))
    assert bm.saving_off is False
    assert "mods/a.jar" in bm.last_error


def test_flush_without_confirmation_aborts(running, server_dir, monkeypatch):
    cfg, ctl, bm, events = running(["--flush-reply", ""])
    calls = []
    monkeypatch.setattr(sm, "snapshot_copy", lambda *a, **k: calls.append(1))
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    assert "could not confirm" in str(exc.value)
    assert _received(server_dir)[-1] == "save-on"
    assert calls == []


def test_refuses_when_rcon_down_but_process_running(running, server_dir):
    cfg, ctl, bm, events = running()
    bm.rcon = RecordingRcon(up=False)
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    assert "RCON" in str(exc.value)
    assert "save-off" not in bm.rcon.sent
    assert "save-off" not in _received(server_dir)


@pytest.mark.parametrize("state", [S.STARTING, S.STOPPING])
def test_refuses_while_starting_or_stopping(config_factory, state):
    cfg = sm.load_config(config_factory())
    ctl = StubController(state, cfg.manager_dir)
    rcon = RecordingRcon()
    bm = sm.BackupManager(cfg, ctl, rcon, sm.EventBus())
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    assert state.value.lower() in str(exc.value).lower()
    assert rcon.sent == []


def test_offline_backup_makes_no_rcon_calls(fake_env):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    info = bm.run_backup("manual")
    assert info.mode == "offline"
    assert not any(c.startswith("save") for c in rcon.sent)
    assert _finals(cfg) == [info.name]


def test_concurrent_backup_rejected(fake_env, monkeypatch):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    gate = threading.Event()
    real = sm.snapshot_copy

    def slow(*a, **k):
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(sm, "snapshot_copy", slow)
    assert bm.start_async("manual") is True
    assert wait_for(lambda: bm.is_running(), 5)
    events.drain()
    assert bm.start_async("manual") is False
    errs = [e for e in events.drain() if e.kind == "error"]
    assert errs and "already running" in errs[0].message
    gate.set()
    assert wait_for(lambda: not bm.is_running(), 10)
    assert len(_finals(cfg)) == 1


def test_post_shutdown_backup_after_clean_stop(running):
    cfg, ctl, bm, events = running()
    ctl.request_graceful_stop()
    assert wait_for(lambda: ctl.state is S.STOPPED, 10, ctl.poll)
    assert wait_for(lambda: not bm.is_running() and _finals(cfg), 15)
    b = sm.list_backups(cfg.backups_dir, cfg.backup_zip_name)
    assert len(b) == 1 and b[0].trigger == "post-shutdown" and b[0].mode == "offline"


def test_no_auto_backup_after_crash(running):
    cfg, ctl, bm, events = running(["--crash-after", "1"])
    assert wait_for(lambda: ctl.state is S.FAILED, 10, ctl.poll)
    time.sleep(1)
    assert not bm.is_running() and _finals(cfg) == []


def test_hourly_due(config_factory):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir, running_since=1000.0)
    bm = sm.BackupManager(cfg, ctl, RecordingRcon(), sm.EventBus())
    assert bm.next_hourly_due() == 4600.0
    bm.last_success = 3000.0
    assert bm.next_hourly_due() == 6600.0
    ctl.state = S.STOPPED
    assert bm.next_hourly_due() is None


def test_hourly_tick_starts_backup_and_failure_backs_off(config_factory, monkeypatch):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir, running_since=0.0)
    bm = sm.BackupManager(cfg, ctl, RecordingRcon(), sm.EventBus())
    started = []
    monkeypatch.setattr(bm, "start_async", lambda trigger, wait_for_lock=False: started.append(trigger) or True)
    bm.hourly_tick(100.0)
    assert started == []
    bm.hourly_tick(3600.0)
    assert started == ["hourly"]
    bm.hourly_failed_at = 3600.0  # what a failed hourly run records
    bm.hourly_tick(3700.0)
    assert started == ["hourly"]          # no retry within 5 minutes
    bm.hourly_tick(3600.0 + 301)
    assert started == ["hourly", "hourly"]


def test_saving_off_flag_when_save_on_fails(running):
    cfg, ctl, bm, events = running(["--fail-save-on"])
    events.drain()
    bm.run_backup("manual")  # the copy itself is consistent, so the backup completes
    assert bm.saving_off is True
    assert any(e.kind == "saving_off" for e in events.drain())
    healthy = FakeRconServer(password="test-pass").start()
    try:
        bm.rcon = sm.RconClient("127.0.0.1", healthy.port, "test-pass", 2.0)
        assert bm.retry_save_on() is True
        assert bm.saving_off is False
        assert healthy.received == ["save-on"]
    finally:
        healthy.close()


def test_failed_backup_keeps_existing(fake_env, monkeypatch):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    for i in range(5):
        d = cfg.backups_dir / f"2026-12-0{i + 1}_10-00-00"
        d.mkdir(parents=True)
        (d / cfg.backup_zip_name).write_bytes(b"z")
        (d / sm.BACKUP_INFO_NAME).write_text(json.dumps({"verified": True}))
    before = _finals(cfg)

    def boom(*a, **k):
        raise sm.BackupError("verify failed")
    monkeypatch.setattr(sm, "verify_zip", boom)
    with pytest.raises(sm.BackupError):
        bm.run_backup("manual")
    assert _finals(cfg) == before
    assert not list(cfg.backups_dir.glob(".tmp-*"))


def test_successful_backup_rotates_to_keep(fake_env):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    for i in range(5):
        d = cfg.backups_dir / f"2026-12-0{i + 1}_10-00-00"
        d.mkdir(parents=True)
        (d / cfg.backup_zip_name).write_bytes(b"z")
        (d / sm.BACKUP_INFO_NAME).write_text(json.dumps({"verified": True}))
    info = bm.run_backup("manual")
    finals = _finals(cfg)
    assert len(finals) == 5 and finals[0] == info.name
    assert "2026-12-01_10-00-00" not in finals


def test_start_blocked_during_offline_copy_integration(fake_env, monkeypatch):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    gate = threading.Event()
    real = sm.snapshot_copy

    def slow(*a, **k):
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(sm, "snapshot_copy", slow)
    bm.start_async("manual")
    assert wait_for(lambda: bm.copy_phase.is_set(), 5)
    with pytest.raises(sm.ManagerError) as exc:
        ctl.start()
    assert "backup" in str(exc.value).lower()
    gate.set()
    assert wait_for(lambda: not bm.is_running(), 10)


def test_stop_waits_for_online_copy(running, server_dir, monkeypatch):
    cfg, ctl, bm, events = running()
    gate = threading.Event()
    real = sm.snapshot_copy

    def slow(*a, **k):
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(sm, "snapshot_copy", slow)
    bm.start_async("manual")
    assert wait_for(lambda: bm.copy_phase.is_set(), 5)
    t = threading.Thread(target=ctl.request_graceful_stop)
    t.start()
    time.sleep(0.6)
    assert ctl.state is S.RUNNING and "stop" not in _received(server_dir)
    gate.set()
    t.join(10)
    got = _received(server_dir)
    assert got.index("save-on") < got.index("stop"), got
    assert wait_for(lambda: ctl.state is S.STOPPED, 10, ctl.poll)
    assert wait_for(lambda: not bm.is_running() and len(_finals(cfg)) == 2, 15)


# ----- final-review regression tests -------------------------------------------
def test_snapshot_cleanup_failure_keeps_verified_backup(fake_env, monkeypatch):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    real = sm.shutil.rmtree

    def rmtree(path, *a, **k):
        if str(path).endswith("snapshot"):
            raise PermissionError(5, "Access is denied")
        return real(path, *a, **k)
    monkeypatch.setattr(sm.shutil, "rmtree", rmtree)
    info = bm.run_backup("manual")
    assert info.verified and (info.path / cfg.backup_zip_name).exists()
    assert bm.last_error is None


def test_rm_error_handler_clears_readonly(tmp_path):
    import os
    import stat
    f = tmp_path / "ro.txt"
    f.write_text("x")
    os.chmod(f, stat.S_IREAD)
    calls = []
    sm._on_rm_error(lambda p: calls.append(p), str(f), None)
    assert calls == [str(f)]
    assert os.stat(f).st_mode & stat.S_IWRITE


def test_user_command_waits_for_copy(config_factory):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir)
    rcon = RecordingRcon()
    engine = sm.Engine(cfg, sm.EventBus(), rcon=rcon, controller=ctl)
    engine.backup.copy_phase.set()
    result = []
    t = threading.Thread(target=lambda: result.append(engine.send_user_command("save-all")))
    t.start()
    time.sleep(0.5)
    assert "save-all" not in rcon.sent
    engine.backup.copy_phase.clear()
    t.join(5)
    assert rcon.sent == ["save-all"] and result


def test_timer_command_waits_for_copy(config_factory):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir)
    rcon = RecordingRcon()
    engine = sm.Engine(cfg, sm.EventBus(), rcon=rcon, controller=ctl)
    engine.backup.copy_phase.set()
    t = threading.Thread(target=engine.scheduler._send, args=("save-all",))
    t.start()
    time.sleep(0.5)
    assert "save-all" not in rcon.sent
    engine.backup.copy_phase.clear()
    t.join(5)
    assert rcon.sent == ["save-all"]


# ----- leftovers from the first review ------------------------------------------------
def test_offline_copy_aborts_if_a_server_starts_from_outside(fake_env, monkeypatch, server_dir):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    for i in range(5):
        (server_dir / f"extra{i}.txt").write_text("x")
    bm.EXTERNAL_CHECK_S = 0.0
    answers = iter([(sm.Detect.NONE, None)] + [(sm.Detect.FOUND, 4321)] * 100)
    monkeypatch.setattr(sm, "detect_running_server", lambda *a, **k: next(answers))
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    assert "started" in str(exc.value) and "4321" in str(exc.value)
    assert _finals(cfg) == []
    assert not any(p.name.startswith(sm.TMP_PREFIX) for p in cfg.backups_dir.iterdir())


def test_hourly_retry_backs_off_after_repeated_failures(config_factory):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir, running_since=0.0)
    bm = sm.BackupManager(cfg, ctl, RecordingRcon(), sm.EventBus())
    bm.hourly_failed_at = 3600.0
    for failures, wait in ((1, 300), (2, 600), (3, 1200), (4, 2400), (5, 3600), (9, 3600)):
        bm.hourly_failures = failures
        assert bm.next_hourly_due() == 3600.0 + wait, failures


def test_hourly_failure_count_increments_and_resets(config_factory, monkeypatch):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir, running_since=0.0)
    bm = sm.BackupManager(cfg, ctl, RecordingRcon(), sm.EventBus())

    def fail(trigger):
        raise sm.BackupError("nope")
    monkeypatch.setattr(bm, "_run_locked", fail)
    for n in (1, 2):
        with pytest.raises(sm.BackupError):
            bm.run_backup("hourly")
        assert bm.hourly_failures == n
    with pytest.raises(sm.BackupError):
        bm.run_backup("manual")           # manual failures don't count
    assert bm.hourly_failures == 2
    monkeypatch.setattr(bm, "_run_locked", lambda trigger: "ok")
    bm.run_backup("hourly")
    assert bm.hourly_failures == 0


def test_abort_request_stops_online_copy_and_save_on_is_sent(running, server_dir, monkeypatch):
    cfg, ctl, bm, events = running()
    for i in range(5):
        (server_dir / f"extra{i}.txt").write_text("x")
    orig = bm._set_progress

    def progress(phase, frac):
        if phase == "copying":
            bm.request_abort("Windows is logging off")
        orig(phase, frac)
    monkeypatch.setattr(bm, "_set_progress", progress)
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    assert "logging off" in str(exc.value)
    assert "save-on" in _received(server_dir)
    assert _finals(cfg) == []
    monkeypatch.setattr(bm, "_set_progress", orig)
    bm.run_backup("manual")               # the abort request does not stick
    assert len(_finals(cfg)) == 1


def test_long_path_helper():
    lp = sm.long_path
    short = r"D:\MC-SERVER\backups\x.txt"
    assert lp(short, windows=False) == short
    assert lp(short, windows=True) == "\\\\?\\" + short
    assert lp("\\\\?\\" + short, windows=True) == "\\\\?\\" + short
    assert lp(r"\\nas\share\b", windows=True) == "\\\\?\\UNC\\nas\\share\\b"


def test_external_start_check_is_rare_and_skips_rcon(fake_env, monkeypatch, server_dir):
    # On Windows a refused RCON connect takes ~2 s; the in-copy check must not use
    # RCON, and a slow check must not run again for every following file.
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    for i in range(30):
        (server_dir / f"extra{i}.txt").write_text("x")
    bm.EXTERNAL_CHECK_S = 0.2
    calls = []

    def slow_detect(*a, use_rcon=True, **k):
        calls.append(use_rcon)
        if len(calls) > 1:
            time.sleep(0.25)  # slower than EXTERNAL_CHECK_S
        return sm.Detect.NONE, None
    monkeypatch.setattr(sm, "detect_running_server", slow_detect)
    bm.run_backup("manual")
    in_copy = calls[1:]                       # calls[0] is decide_mode
    assert in_copy and all(u is False for u in in_copy)
    assert len(in_copy) <= 6, len(in_copy)    # not one per file (30+ files)


def test_abort_during_last_file_is_still_caught(running, server_dir, monkeypatch):
    cfg, ctl, bm, events = running()
    orig = bm._set_progress

    def progress(phase, frac):
        if phase == "copying" and frac >= 1.0:   # the last file has just been copied
            bm.request_abort("Windows is logging off")
        orig(phase, frac)
    monkeypatch.setattr(bm, "_set_progress", progress)
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    assert "logging off" in str(exc.value)
    assert _finals(cfg) == []


def test_server_started_during_last_seconds_of_offline_copy_is_caught(fake_env, monkeypatch):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    bm.EXTERNAL_CHECK_S = 1000.0   # only the first in-copy check and the final one run
    answers = iter([(sm.Detect.NONE, None), (sm.Detect.NONE, None), (sm.Detect.FOUND, 77)])
    monkeypatch.setattr(sm, "detect_running_server", lambda *a, **k: next(answers))
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    assert "77" in str(exc.value)
    assert _finals(cfg) == []


def test_backup_info_records_real_creation_time(fake_env):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    before = time.time()
    info = bm.run_backup("manual")
    data = json.loads((info.path / sm.BACKUP_INFO_NAME).read_text())
    assert before - 1 <= data["created_epoch"] <= time.time() + 1


def test_hourly_failure_count_resets_when_the_server_is_running_again(config_factory):
    cfg = sm.load_config(config_factory())
    ctl = StubController(S.RUNNING, cfg.manager_dir, running_since=0.0)
    bm = sm.BackupManager(cfg, ctl, RecordingRcon(), sm.EventBus())
    bm.hourly_failures = 5
    bm.hourly_failed_at = 100.0
    bm.on_server_transition(S.STARTING, S.RUNNING, False)
    assert bm.hourly_failures == 0 and bm.hourly_failed_at is None


def test_uninspectable_java_during_offline_copy_is_reported_honestly(fake_env, monkeypatch):
    cfg, ctl, bm, events, rcon = _stopped(fake_env)
    answers = iter([(sm.Detect.NONE, None)] + [(sm.Detect.UNKNOWN, None)] * 100)
    monkeypatch.setattr(sm, "detect_running_server", lambda *a, **k: next(answers))
    with pytest.raises(sm.BackupError) as exc:
        bm.run_backup("manual")
    msg = str(exc.value)
    assert "can't" in msg and "was started" not in msg
    assert _finals(cfg) == []
