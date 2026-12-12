"""Task 8 tests: Engine + tkinter GUI (run under xvfb-run)."""
from __future__ import annotations

import pytest

tk = pytest.importorskip("tkinter")

import server_manager as sm  # noqa: E402
from conftest import wait_for  # noqa: E402
from fakes import RecordingRcon, StubController  # noqa: E402

S = sm.ServerState


@pytest.fixture
def app_env(config_factory):
    try:
        probe = tk.Tk()
        probe.destroy()
    except tk.TclError:
        pytest.skip("no display")
    cfg = sm.load_config(config_factory())
    events = sm.EventBus()
    ctl = StubController(S.STOPPED, cfg.manager_dir)
    rcon = RecordingRcon()
    engine = sm.Engine(cfg, events, rcon=rcon, controller=ctl)
    app = sm.ManagerApp(engine)
    app._confirm = lambda *a, **k: True
    yield app, engine, ctl, rcon, events
    if not app.closed:
        app.destroy()


def _disabled(button) -> bool:
    return button.instate(["disabled"])


def test_app_opens_refreshes_and_closes(app_env):
    app, engine, ctl, rcon, events = app_env
    events.post("info", "hello")
    app.refresh(full=True)
    assert "hello" in app.messages.get("1.0", "end")
    app.on_close()
    assert app.closed


def test_buttons_follow_state(app_env):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.RUNNING
    app.refresh(full=True)
    assert _disabled(app.buttons["start"]) and not _disabled(app.buttons["stop"])
    assert not _disabled(app.buttons["rcon"])
    ctl.state = S.STOPPED
    app.refresh(full=True)
    assert not _disabled(app.buttons["start"]) and _disabled(app.buttons["stop"])
    assert _disabled(app.buttons["rcon"])
    assert not _disabled(app.buttons["backup"])


def test_saving_off_banner_visible_only_when_flag_set(app_env):
    app, engine, ctl, rcon, events = app_env
    app.refresh(full=True)
    assert app.banner.winfo_manager() == ""
    engine.backup.saving_off = True
    app.refresh(full=True)
    assert app.banner.winfo_manager() != ""
    engine.backup.saving_off = False
    app.refresh(full=True)
    assert app.banner.winfo_manager() == ""


def test_stop_dialog_force_requires_KILL(app_env):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.RUNNING
    dlg = app.open_stop_dialog()
    dlg.kill_var.set("kill")
    dlg.on_force_kill()
    assert ctl.kill_calls == []
    assert "KILL" in dlg.message_var.get()
    dlg.kill_var.set("KILL")
    dlg.on_force_kill()
    assert wait_for(lambda: ctl.kill_calls == ["KILL"], 3)


def test_stop_dialog_graceful(app_env):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.RUNNING
    dlg = app.open_stop_dialog()
    dlg.on_graceful()
    assert wait_for(lambda: ctl.stop_calls == 1, 3)


def test_timers_dialog_rejects_bad_minutes(app_env):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.RUNNING
    dlg = app.open_timers_dialog()
    dlg.minutes_var.set("abc")
    dlg.on_add()
    assert engine.scheduler.timers() == []
    assert "1 to 1440" in dlg.message_var.get()


def test_timers_dialog_adds_command_timer(app_env):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.RUNNING
    dlg = app.open_timers_dialog()
    dlg.action_var.set("command")
    dlg.minutes_var.set("5")
    dlg.command_var.set("say hi")
    dlg.on_add()
    timers = engine.scheduler.timers()
    assert len(timers) == 1 and timers[0].command == "say hi"
    dlg.command_var.set("stop")
    dlg.on_add()
    assert len(engine.scheduler.timers()) == 1
    assert "Stop" in dlg.message_var.get()


def test_rcon_dialog_sends_and_blocks(app_env):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.RUNNING
    dlg = app.open_rcon_dialog()
    dlg.cmd_var.set("say hello")
    dlg.on_send()
    assert wait_for(lambda: (dlg.poll_result() or True) and "ok:say hello" in dlg.output.get("1.0", "end"), 3)
    dlg.cmd_var.set("save-off")
    dlg.on_send()
    assert wait_for(lambda: (dlg.poll_result() or True) and "reserved" in dlg.output.get("1.0", "end"), 3)
    assert "save-off" not in rcon.sent


def test_backups_dialog_lists(app_env):
    app, engine, ctl, rcon, events = app_env
    d = engine.cfg.backups_dir / "2026-12-11_10-00-00"
    d.mkdir(parents=True)
    (d / engine.cfg.backup_zip_name).write_bytes(b"zip")
    (d / sm.BACKUP_INFO_NAME).write_text('{"verified": true, "trigger": "hourly", "mode": "online", "file_count": 3}')
    dlg = app.open_backups_dialog()
    dlg.reload()
    rows = [dlg.tree.item(i, "values") for i in dlg.tree.get_children()]
    assert rows and rows[0][0] == "2026-12-11_10-00-00" and "hourly" in rows[0]


def test_close_waits_for_backup(app_env, monkeypatch):
    app, engine, ctl, rcon, events = app_env
    running = [True]
    monkeypatch.setattr(engine.backup, "is_running", lambda: running[0])
    app.on_close()
    app.refresh(full=True)
    app.refresh(full=True)
    assert not app.closed and app.winfo_exists()
    running[0] = False
    app.refresh(full=True)
    assert app.closed


def test_close_cancels_timers(app_env):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.RUNNING
    engine.scheduler.add_shutdown(30)
    app.on_close()
    assert app.closed and engine.scheduler.timers() == []


def test_parse_xmx_gb():
    assert sm.parse_xmx_gb(["-Xms4G", "-Xmx7G"]) == 7.0
    assert sm.parse_xmx_gb(["-Xmx7168M"]) == 7.0
    assert sm.parse_xmx_gb(["-Xmx7168m"]) == 7.0
    assert sm.parse_xmx_gb([]) is None


def test_draw_graph_handles_empty_and_none(app_env):
    app, *_ = app_env
    c = tk.Canvas(app, width=200, height=80)
    sm.draw_graph(c, [], 100, None, "#3a7")
    sm.draw_graph(c, [None, None], 100, 50, "#3a7")
    sm.draw_graph(c, [1.0, None, 3.0, 4.0, 120.0], 100, 50, "#3a7")
    assert c.find_all()


def test_engine_send_user_command_rules(app_env):
    app, engine, ctl, rcon, events = app_env
    with pytest.raises(sm.ManagerError):
        engine.send_user_command("say hi")  # not running
    ctl.state = S.RUNNING
    with pytest.raises(sm.ManagerError) as exc:
        engine.send_user_command("/stop")
    assert "Stop" in str(exc.value)
    assert engine.send_user_command("say hi") == "ok:say hi"


def test_engine_run_async_reports_errors(app_env):
    app, engine, ctl, rcon, events = app_env
    events.drain()

    def bad():
        raise sm.ManagerError("nope")

    def worse():
        raise RuntimeError("boom")
    engine.run_async(bad, label="t1")
    engine.run_async(worse, label="t2")
    got = []
    assert wait_for(lambda: got.extend(events.drain()) or len([e for e in got if e.kind == "error"]) == 2, 3)
    msgs = [e.message for e in got if e.kind == "error"]
    assert "nope" in msgs[0] or "nope" in msgs[1]
    assert any("t2" in m and "manager.log" in m for m in msgs)


def test_engine_loop_survives_exceptions(app_env, monkeypatch):
    app, engine, ctl, rcon, events = app_env
    calls = []

    def flaky():
        calls.append(1)
        raise RuntimeError("poll broke")
    ctl.poll = flaky
    engine.LOOP_INTERVAL_S = 0.05
    engine.start_loop()
    assert wait_for(lambda: len(calls) >= 3, 3)
    engine.stop_loop()


def test_timers_dialog_adds_start_timer_while_stopped(app_env, monkeypatch):
    app, engine, ctl, rcon, events = app_env
    ctl.state = S.STOPPED
    dlg = app.open_timers_dialog()
    assert "disabled" not in dlg.add_btn.state()
    monkeypatch.setattr(app, "_confirm", lambda *a, **k: True)
    dlg.action_var.set("start")
    dlg.minutes_var.set("5")
    dlg.on_add()
    timers = engine.scheduler.timers()
    assert len(timers) == 1 and timers[0].action == "start"
    assert dlg.message_var.get() == ""


def test_dark_theme_applied_to_window_and_dialogs(app_env):
    app, engine, ctl, rcon, events = app_env
    th = sm.THEME
    from tkinter import ttk
    style = ttk.Style(app)
    assert style.lookup("TFrame", "background") == th["bg"]
    assert style.lookup("TLabel", "foreground") == th["fg"]
    assert style.lookup("TButton", "background") == th["button"]
    assert style.lookup("Treeview", "fieldbackground") == th["field"]
    assert style.lookup("TCombobox", "fieldbackground") == th["field"]
    from tkinter import ttk as _ttk
    cb = _ttk.Combobox(app, values=["a"])
    popdown = cb.tk.eval(f"ttk::combobox::PopdownWindow {cb}")
    assert cb.tk.eval(f"{popdown}.f.l cget -background") == th["field"]
    assert str(app.cget("bg")) == th["bg"]
    assert str(app.messages.cget("bg")) == th["field"]
    assert str(app.messages.cget("fg")) == th["fg"]
    assert str(app.cpu_canvas.cget("bg")) == th["graph_bg"]
    dlg = app.open_rcon_dialog()
    assert str(dlg.cget("bg")) == th["bg"]
    assert str(dlg.output.cget("bg")) == th["field"]


def test_emergency_save_on_cancels_copy_and_sends_save_on(app_env):
    app, engine, ctl, rcon, events = app_env
    engine.backup.copy_phase.set()
    try:
        engine.emergency_save_on()
    finally:
        engine.backup.copy_phase.clear()
    assert "save-on" in rcon.sent
    assert engine.backup._abort_reason and "logging off" in engine.backup._abort_reason


def test_status_lists_backups_folder_at_most_every_10s(app_env, monkeypatch):
    app, engine, ctl, rcon, events = app_env
    calls = []
    real = sm.list_backups
    monkeypatch.setattr(sm, "list_backups", lambda *a: calls.append(1) or real(*a))
    clock = [1000.0]
    monkeypatch.setattr(engine, "_clock", lambda: clock[0])
    engine.status()
    engine.status()
    assert len(calls) == 1
    clock[0] += 10
    engine.status()
    assert len(calls) == 2
    engine.backup._pending = 1      # a backup starts -> refresh at once
    engine.status()
    engine.backup._pending = 0      # ... and when it ends
    engine.status()
    assert len(calls) == 4


def test_tk_callback_errors_are_logged(app_env):
    import logging
    app, engine, ctl, rcon, events = app_env
    records = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))
    h = Grab(level=logging.ERROR)
    sm.get_log().addHandler(h)
    try:
        try:
            raise ValueError("boom in a button")
        except ValueError as e:
            app.report_callback_exception(type(e), e, e.__traceback__)
    finally:
        sm.get_log().removeHandler(h)
    assert any("boom in a button" in r and "Traceback" in r for r in records)
    assert any("boom in a button" in ev.message for ev in events.drain())


def test_window_title_shows_package_folder(app_env):
    app, engine, ctl, rcon, events = app_env
    assert app.title() == sm.window_title(engine.cfg)
