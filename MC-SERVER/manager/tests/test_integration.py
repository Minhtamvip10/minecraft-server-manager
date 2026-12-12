"""Task 9 tests: end-to-end engine cycles, main() startup errors, safety scans."""
from __future__ import annotations

import ast

import server_manager as sm
from conftest import ROOT, wait_for, write_properties

S = sm.ServerState


def _engine(fake_env, fake_args=(), **over):
    make_cfg, make_controller = fake_env
    cfg = make_cfg(fake_args, **over)
    sm.setup_logging(cfg.manager_dir / sm.LOG_FILE_NAME)
    events = sm.EventBus()
    engine = sm.Engine(cfg, events)
    engine.controller.PING_EVERY_S = 0.3
    engine.LOOP_INTERVAL_S = 0.1
    clock = [10_000.0]
    engine.scheduler.clock = lambda: clock[0]
    return cfg, engine, clock


def _received(server_dir):
    p = server_dir / "fake_rcon_received.txt"
    return p.read_text().splitlines() if p.exists() else []


def _finals(cfg):
    return sm.list_backups(cfg.backups_dir, cfg.backup_zip_name)


def _run_clean_cycle(fake_env, server_dir, fake_args=()):
    cfg, engine, clock = _engine(fake_env, fake_args)
    engine.start_loop()
    try:
        engine.controller.start()
        assert wait_for(lambda: engine.controller.state is S.RUNNING, 10)
        engine.backup.run_backup("manual")
        engine.scheduler.add_command(1, "say hi")
        clock[0] += 60
        assert wait_for(lambda: "say hi" in _received(server_dir), 5)
        engine.scheduler.add_shutdown(1)
        clock[0] += 60
        assert wait_for(lambda: engine.controller.state is S.STOPPED, 15)
        assert wait_for(lambda: not engine.backup.is_running() and len(_finals(cfg)) == 2, 20)
    finally:
        engine.stop_loop()
    return cfg, engine


def test_end_to_end_clean_cycle(fake_env, server_dir):
    cfg, engine = _run_clean_cycle(fake_env, server_dir)
    backups = _finals(cfg)
    assert all(b.verified for b in backups)
    assert sorted(b.trigger for b in backups) == ["manual", "post-shutdown"]
    assert not (cfg.manager_dir / sm.STATE_FILE_NAME).exists()
    assert engine.scheduler.timers() == []


def test_end_to_end_crash_no_auto_backup(fake_env):
    cfg, engine, clock = _engine(fake_env, ["--crash-after", "2"])
    engine.start_loop()
    try:
        engine.controller.start()
        assert wait_for(lambda: engine.controller.state is S.RUNNING, 10)
        engine.scheduler.add_shutdown(30)
        assert wait_for(lambda: engine.controller.state is S.FAILED, 10)
        import time
        time.sleep(1)
        assert _finals(cfg) == [] and not engine.backup.is_running()
        assert engine.scheduler.timers() == []
    finally:
        engine.stop_loop()


def test_password_never_logged(fake_env, server_dir):
    props = {"enable-rcon": "true", "rcon.port": "0", "rcon.password": "S3cretPW!", "level-name": "world"}
    write_properties(server_dir, props)
    cfg, engine = _run_clean_cycle(fake_env, server_dir, ["--password", "S3cretPW!"])
    assert cfg.rcon_password == "S3cretPW!"
    engine.events.post("error", "oops S3cretPW! leaked?")
    for h in sm.get_log().handlers:
        h.flush()
    text = (cfg.manager_dir / sm.LOG_FILE_NAME).read_text(encoding="utf-8")
    assert "Backup" in text and "S3cretPW!" not in text


def test_main_bad_config_returns_2(tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(sm, "show_startup_error", lambda text: shown.append(text))
    cfg = tmp_path / "config.json"
    cfg.write_text('{\n  "server_dir": "D:\\MC-SERVER\\SV\\SV1"\n}\n', encoding="utf-8")
    assert sm.main(["--config", str(cfg)]) == 2
    assert shown and "line 2" in shown[0]
    log = (tmp_path / sm.LOG_FILE_NAME).read_text(encoding="utf-8")
    assert "line 2" in log


def test_main_missing_dependency_returns_3(tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(sm, "show_startup_error", lambda text: shown.append(text))
    monkeypatch.setattr(sm, "MISSING_DEPENDENCIES", ["psutil"])
    assert sm.main(["--config", str(tmp_path / "config.json")]) == 3
    assert "pip install -r requirements.txt" in shown[0]


def test_startup_messages(fake_env, server_dir):
    make_cfg, _ = fake_env
    cfg = make_cfg()
    (cfg.backups_dir / ".tmp-2026-12-11_10-00-00").mkdir(parents=True)
    write_properties(server_dir, {"r.password": "x", "enable-rcon": "true"})
    events = sm.EventBus()
    sm.post_startup_checks(cfg, events)
    msgs = " ".join(e.message for e in events.drain())
    assert "rcon.password" in msgs
    assert ".tmp-2026-12-11_10-00-00" in msgs
    assert not (cfg.backups_dir / ".tmp-2026-12-11_10-00-00").exists()
    cfg.server_dir = cfg.server_dir / "nope"
    sm.post_startup_checks(cfg, events)
    assert any("not found" in e.message for e in events.drain())


def test_no_kill_outside_force_kill():
    tree = ast.parse((ROOT / "server_manager.py").read_text(encoding="utf-8"))
    offenders = []

    def visit(node, func=None):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = node.name
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("kill", "terminate", "send_signal")):
            if func != "force_kill":
                offenders.append((func, node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, func)
    visit(tree)
    assert offenders == []


def test_python_310_syntax():
    """The file must stay compatible with Python 3.10 (no 3.11+ syntax)."""
    src = (ROOT / "server_manager.py").read_text(encoding="utf-8")
    ast.parse(src, feature_version=(3, 10))


def test_launcher_and_docs_exist():
    bat = (ROOT / "Start Manager.bat").read_bytes()
    assert b"\r\n" in bat and b"pythonw" in bat and b"server_manager.py" in bat
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in ("rcon.password", "pip install -r requirements.txt", "Restore",
                   "save-off", "Giving the manager to someone else",
                   "Copy the backup you want OUT of the backups folder first",
                   "Several servers"):
        assert needle in readme, needle
    assert "Java 25" in readme and "eula=true" in readme and "26.1" in readme
    assert "rcon.ip" not in readme  # not a real server.properties setting
    summary = (ROOT / "README(summary)-ForUsers.txt").read_text(encoding="utf-8")
    assert "rcon.ip" not in summary and "eula=true" in summary and "Java 25" in summary
    assert "server_state.json" in summary and "close the manager" in summary
    for needle in ("SV\\SV1", "server-port", "rcon.port", "NEVER forward port 25575",
                   "copy the whole folder"):
        assert needle in summary, needle


def test_launcher_checks_python_and_installs_packages():
    bat = (ROOT / "Start Manager.bat").read_bytes().decode("utf-8")
    assert "\r\n" in bat
    for needle in ("python.org", "pip install -r requirements.txt", "import rcon, psutil",
                   "import tkinter", "pythonw", "server_manager.py", 'cd /d "%~dp0"'):
        assert needle in bat, needle
    # every error message waits for a key press, so the window doesn't vanish
    assert bat.count("pause") >= 3
    # the old launcher line must keep working for paths with spaces
    assert '"%~dp0%APP%"' in bat and 'set "APP=mod_manager.py"' in bat
    # the window launcher must belong to the Python that was checked
    assert 'if "%PYCON%"=="python"' in bat and "pyw -3" in bat
    # no windowless launcher: run with a console so errors stay visible
    assert '%PYCON% "%~dp0%APP%"' in bat


def test_single_instance_lock(tmp_path, monkeypatch):
    lock_path = tmp_path / "manager.lock"
    first = sm.acquire_instance_lock(lock_path)
    assert first is not None
    assert sm.acquire_instance_lock(lock_path) is None
    shown = []
    monkeypatch.setattr(sm, "show_startup_error", lambda text: shown.append(text))
    (tmp_path / "config.json").write_text("{}")
    monkeypatch.setattr(sm, "INSTANCE_LOCK_NAME", "manager.lock")
    assert sm.main(["--config", str(tmp_path / "config.json")]) == 4
    assert "already open" in shown[0]
    sm.release_instance_lock(first)
    assert sm.acquire_instance_lock(lock_path) is not None


def test_main_logs_unexpected_errors(tmp_path, monkeypatch, config_factory):
    cfg_path = config_factory()
    monkeypatch.setattr(sm, "show_startup_error", lambda text: None)

    def broken(*a, **k):
        raise RuntimeError("unexpected crash in startup")
    monkeypatch.setattr(sm, "_main_locked", broken)
    assert sm.main(["--config", str(cfg_path)]) == 1
    log = (cfg_path.parent / sm.LOG_FILE_NAME).read_text(encoding="utf-8")
    assert "unexpected crash in startup" in log
