"""Task 1 tests: config loading, server.properties checks, logging, events."""
from __future__ import annotations

from pathlib import Path

import pytest

import server_manager as sm
from conftest import ROOT, write_properties


def test_load_example_config():
    cfg = sm.load_config(ROOT / "config.example.json")
    assert cfg.server_dir == Path("C:/MinecraftServer")
    assert cfg.backups_dir == Path("C:/MinecraftServer-backups")
    assert cfg.keep_backups == 5
    assert cfg.backup_interval_min == 60
    assert cfg.backup_zip_name == "server-backup.zip"
    assert cfg.shutdown_warnings_s == [600, 300, 60, 30, 10]
    assert cfg.java_args[-3:] == ["-jar", "server.jar", "nogui"]


def test_load_config_backslash_hint(tmp_path):
    p = tmp_path / "config.json"
    p.write_text('{\n  "server_dir": "D:\\MC-SERVER\\SV\\SV1",\n  "java_path": "x"\n}\n',
                 encoding="utf-8")
    with pytest.raises(sm.ConfigError) as exc:
        sm.load_config(p)
    msg = str(exc.value)
    assert "line 2" in msg
    assert "/" in msg


def test_load_config_missing_key(config_factory):
    p = config_factory()
    import json
    data = json.loads(p.read_text())
    del data["server_dir"]
    p.write_text(json.dumps(data))
    with pytest.raises(sm.ConfigError) as exc:
        sm.load_config(p)
    assert "server_dir" in str(exc.value)


def test_password_from_properties(config_factory, server_dir):
    write_properties(server_dir, {"enable-rcon": "true", "rcon.password": "abc"})
    cfg = sm.load_config(config_factory(rcon_password=""))
    assert cfg.rcon_password == "abc"
    cfg2 = sm.load_config(config_factory(rcon_password="from-config"))
    assert cfg2.rcon_password == "from-config"


def test_relative_paths_resolve_against_config_folder(config_factory):
    p = config_factory(backups_dir="../backups-rel")
    cfg = sm.load_config(p)
    assert cfg.backups_dir == (p.parent / "../backups-rel").resolve()
    assert cfg.manager_dir == p.parent.resolve()


def test_check_properties_flags_problems(config_factory):
    cfg = sm.load_config(config_factory())
    props = {"r.password": "x", "enable-rcon": "false",
             "conhide-online-players": "false", "rcon.port": "25576"}
    warnings = sm.check_server_properties(props, cfg)
    assert len(warnings) == 4
    text = " ".join(warnings)
    for needle in ("rcon.password", "enable-rcon", "hide-online-players", "25576"):
        assert needle in text
    assert all("=x" not in w and "'x'" not in w for w in warnings)


def test_check_properties_clean(config_factory):
    cfg = sm.load_config(config_factory())
    props = {"enable-rcon": "true", "rcon.password": "pw", "rcon.port": "25575"}
    assert sm.check_server_properties(props, cfg) == []


def test_redaction(tmp_path):
    log_path = tmp_path / "manager.log"
    log = sm.setup_logging(log_path)
    sm.register_secret("hunter2")
    log.info("pw hunter2")
    log.error("args %s", "hunter2")
    for h in log.handlers:
        h.flush()
    text = log_path.read_text(encoding="utf-8")
    assert "****" in text
    assert "hunter2" not in text


def test_eventbus_drain_order_and_empty():
    bus = sm.EventBus()
    assert bus.drain() == []
    bus.post("info", "one")
    bus.post("error", "two", code=5)
    events = bus.drain()
    assert [e.message for e in events] == ["one", "two"]
    assert events[1].kind == "error"
    assert events[1].data == {"code": 5}
    assert bus.drain() == []


@pytest.mark.parametrize("key,value", [
    ("keep_backups", "5"), ("keep_backups", 0), ("zip_level", 12), ("java_args", "x"),
    ("rcon_port", True), ("backup_interval_min", "60"), ("exclude_dirs", [1, 2]),
    ("shutdown_warnings_s", ["600"]), ("rcon_timeout_s", "5"),
])
def test_config_type_validation(config_factory, key, value):
    with pytest.raises(sm.ConfigError) as exc:
        sm.load_config(config_factory(**{key: value}))
    assert key in str(exc.value)


def test_backups_dir_must_be_outside_server_dir(config_factory, server_dir):
    for inside in (server_dir, server_dir / "backups", server_dir / "a" / "b"):
        with pytest.raises(sm.ConfigError) as exc:
            sm.load_config(config_factory(backups_dir=str(inside)))
        assert "outside" in str(exc.value)
    # the other way round (server folder inside the backups folder) is refused too
    with pytest.raises(sm.ConfigError):
        sm.load_config(config_factory(backups_dir=str(server_dir.parent)))
    # a sibling folder whose name merely starts the same is fine
    sm.load_config(config_factory(backups_dir=str(server_dir.parent / (server_dir.name + "-backups"))))


def test_path_with_backslash_escapes_is_refused(config_factory, server_dir, tmp_path):
    # "D:\backups\new" is valid JSON, but \b and \n turn into invisible control
    # characters; the path must be refused with the backslash hint, not accepted.
    p = config_factory()
    import json
    data = json.loads(p.read_text())
    data["backups_dir"] = str(tmp_path) + "/b\backups\new"
    p.write_text(json.dumps(data))
    with pytest.raises(sm.ConfigError) as exc:
        sm.load_config(p)
    msg = str(exc.value)
    assert "backups_dir" in msg and "/" in msg


def test_parse_minutes_ascii_digits_only():
    for bad in ("²", "١٢", "５"):
        with pytest.raises(ValueError) as exc:
            sm.parse_minutes(bad)
        assert "1 to 1440" in str(exc.value)


# ---------------------------------------------------------------------------
# Portable package: java_path may be just "java" (found automatically)
# ---------------------------------------------------------------------------
def _fake_java(folder: Path) -> Path:
    """Create <folder>/bin/java.exe (and java) and return the .exe path."""
    (folder / "bin").mkdir(parents=True, exist_ok=True)
    exe = folder / "bin" / "java.exe"
    exe.write_bytes(b"x")
    (folder / "bin" / "java").write_bytes(b"x")
    return exe


@pytest.fixture
def no_java_anywhere(monkeypatch):
    import shutil
    monkeypatch.delenv("JAVA_HOME", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
    monkeypatch.setattr(sm, "common_java_locations", lambda: [])


def test_bare_java_uses_java_home(config_factory, tmp_path, monkeypatch, no_java_anywhere):
    _fake_java(tmp_path / "jh")
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "jh"))
    cfg = sm.load_config(config_factory(java_path="java"))
    assert cfg.java_path.parent == tmp_path / "jh" / "bin"
    assert cfg.java_path.name in ("java", "java.exe")
    assert cfg.java_path.exists()
    assert sm.java_problem(cfg) is None


def test_bare_java_falls_back_to_path_when_java_home_is_wrong(config_factory, tmp_path, monkeypatch, no_java_anywhere):
    import shutil
    (tmp_path / "empty-home").mkdir()
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "empty-home"))
    fake = _fake_java(tmp_path / "onpath")
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: str(fake))
    cfg = sm.load_config(config_factory(java_path="java"))
    assert cfg.java_path == fake


def test_bare_java_uses_common_folder(config_factory, tmp_path, monkeypatch, no_java_anywhere):
    found = _fake_java(tmp_path / "common")
    monkeypatch.setattr(sm, "common_java_locations", lambda: [tmp_path / "missing" / "java.exe", found])
    cfg = sm.load_config(config_factory(java_path="java"))
    assert cfg.java_path == found


def test_bare_java_not_found_gives_install_hint(config_factory, no_java_anywhere):
    cfg = sm.load_config(config_factory(java_path="java"))
    assert cfg.java_path == Path("java")
    msg = sm.java_problem(cfg)
    assert "Install Java" in msg and "25" in msg and "reopen the manager" in msg and "java_path" in msg


def test_full_java_path_missing_names_the_path(config_factory, tmp_path):
    cfg = sm.load_config(config_factory(java_path=str(tmp_path / "nope" / "java.exe")))
    msg = sm.java_problem(cfg)
    assert str(tmp_path / "nope" / "java.exe") in msg and "Fix java_path" in msg


def test_full_java_path_is_kept_as_is(config_factory, tmp_path):
    exe = _fake_java(tmp_path / "myjava")
    cfg = sm.load_config(config_factory(java_path=str(exe)))
    assert cfg.java_path == exe
    assert sm.java_problem(cfg) is None


# ---------------------------------------------------------------------------
# Portable package: clear message when the server folder / jar is missing
# ---------------------------------------------------------------------------
def _cfg_for_folder(config_factory, folder: Path, **over):
    return sm.load_config(config_factory(server_dir=str(folder), **over))


def test_server_files_problem_folder_missing(config_factory, tmp_path):
    cfg = _cfg_for_folder(config_factory, tmp_path / "SV" / "SV1")
    msg = sm.server_files_problem(cfg)
    assert msg.startswith("Server folder not found:") and "Put your server files" in msg


def test_server_files_problem_folder_empty(config_factory, tmp_path):
    (tmp_path / "pkgsrv").mkdir()
    msg = sm.server_files_problem(_cfg_for_folder(config_factory, tmp_path / "pkgsrv"))
    assert "is empty" in msg and str(tmp_path / "pkgsrv") in msg


def test_server_files_problem_jar_missing(config_factory, tmp_path):
    (tmp_path / "pkgsrv").mkdir()
    (tmp_path / "pkgsrv" / "server.properties").write_text("x=1")
    msg = sm.server_files_problem(_cfg_for_folder(config_factory, tmp_path / "pkgsrv"))
    assert "server.jar not found" in msg and "java_args" in msg


def test_server_files_problem_none_without_dash_jar(config_factory, tmp_path):
    (tmp_path / "pkgsrv").mkdir()
    (tmp_path / "pkgsrv" / "user_jvm_args.txt").write_text("x")
    cfg = _cfg_for_folder(config_factory, tmp_path / "pkgsrv",
                          java_args=["@user_jvm_args.txt", "nogui"])
    assert sm.server_files_problem(cfg) is None


def test_server_files_problem_none_when_jar_present(config_factory, tmp_path):
    (tmp_path / "pkgsrv").mkdir()
    (tmp_path / "pkgsrv" / "server.jar").write_bytes(b"jar")
    assert sm.server_files_problem(_cfg_for_folder(config_factory, tmp_path / "pkgsrv")) is None


def test_startup_checks_report_missing_jar_as_error(config_factory, tmp_path):
    (tmp_path / "pkgsrv").mkdir()
    (tmp_path / "pkgsrv" / "server.properties").write_text("x=1")
    cfg = _cfg_for_folder(config_factory, tmp_path / "pkgsrv")
    events = sm.EventBus()
    sm.post_startup_checks(cfg, events)
    errors = [e.message for e in events.drain() if e.kind == "error"]
    assert any("server.jar not found" in m for m in errors)


def test_start_refused_when_jar_missing(config_factory, tmp_path):
    (tmp_path / "pkgsrv").mkdir()
    (tmp_path / "pkgsrv" / "server.properties").write_text("x=1")
    cfg = _cfg_for_folder(config_factory, tmp_path / "pkgsrv")
    rcon = sm.RconClient(cfg.rcon_host, cfg.rcon_port, cfg.rcon_password, 1.0)
    ctl = sm.ServerController(cfg, rcon, sm.EventBus())
    with pytest.raises(sm.ManagerError) as exc:
        ctl.start()
    assert "server.jar not found" in str(exc.value)
    assert ctl.pid is None and ctl.state is sm.ServerState.STOPPED


# ---------------------------------------------------------------------------
# Portable package: the window title shows the package folder
# ---------------------------------------------------------------------------
def _cfg_at(manager: Path):
    return sm.Config(manager_dir=manager, server_dir=manager, java_path=Path("java"),
                     backups_dir=manager)


def test_window_title_uses_package_folder_name():
    assert sm.window_title(_cfg_at(Path("/x/MC-SERVER/manager"))) == "Minecraft Server Manager - MC-SERVER"


def test_window_title_keeps_spaces_and_parentheses():
    cfg = _cfg_at(Path("/x/MC-SERVER (copy) 2/manager"))
    assert sm.window_title(cfg).endswith(" - MC-SERVER (copy) 2")


def test_window_title_falls_back_at_drive_root():
    assert sm.window_title(_cfg_at(Path("/manager"))) == "Minecraft Server Manager"


def test_package_config_is_relative_and_loads(no_java_anywhere):
    # dev repo: template/config.json; inside the shipped package it is config.json itself
    pkg_cfg = ROOT / "template" / "config.json"
    if not pkg_cfg.exists():
        pkg_cfg = ROOT / "config.json"
    raw = pkg_cfg.read_text(encoding="utf-8")
    import json
    data = json.loads(raw)
    assert data["server_dir"] == "../SV/SV1" and data["backups_dir"] == "../backups"
    assert data["java_path"] == "java" and data["rcon_password"] == ""
    assert ":" not in data["server_dir"] + data["backups_dir"]  # no drive letter
    cfg = sm.load_config(pkg_cfg)
    assert cfg.server_dir.parts[-2:] == ("SV", "SV1")
    assert cfg.backups_dir.name == "backups"
    assert cfg.java_path == Path("java")
    assert cfg.rcon_port == 25575


# ---------------------------------------------------------------------------
# Review fixes: Java version preference, stale bare java, old-Java warning
# ---------------------------------------------------------------------------
def _java_home_with_release(folder: Path, version: str) -> Path:
    exe = _fake_java(folder)
    (folder / "release").write_text(f'JAVA_VERSION="{version}"\n')
    return exe


def test_java_major_from_release_file_and_folder_name(tmp_path):
    assert sm.java_major(_java_home_with_release(tmp_path / "a", "1.8.0_361")) == 8
    assert sm.java_major(_java_home_with_release(tmp_path / "b", "25.0.1")) == 25
    assert sm.java_major(_fake_java(tmp_path / "jdk-17.0.2")) == 17
    assert sm.java_major(_fake_java(tmp_path / "jre1.8.0_361")) == 8
    assert sm.java_major(_fake_java(tmp_path / "somejava")) is None


def test_common_java_locations_reads_program_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    a = _fake_java(tmp_path / "Eclipse Adoptium" / "jdk-21.0.1")
    b = _fake_java(tmp_path / "Java" / "jdk-17.0.2")
    found = sm.common_java_locations()
    assert a in found and b in found
    monkeypatch.delenv("ProgramFiles")
    assert sm.common_java_locations() == []


def test_bare_java_prefers_the_newest_version(config_factory, tmp_path, monkeypatch, no_java_anywhere):
    old = _java_home_with_release(tmp_path / "jdk-17.0.2", "17.0.2")
    new = _java_home_with_release(tmp_path / "jdk-25.0.1", "25.0.1")
    java8 = _java_home_with_release(tmp_path / "jre1.8.0_361", "1.8.0_361")
    monkeypatch.setenv("JAVA_HOME", str(java8.parent.parent))
    monkeypatch.setattr(sm, "common_java_locations", lambda: [old, new])
    cfg = sm.load_config(config_factory(java_path="java"))
    assert cfg.java_path == new


def test_java_warning_only_for_old_known_java(config_factory, tmp_path):
    old = _java_home_with_release(tmp_path / "jre1.8.0_361", "1.8.0_361")
    new = _java_home_with_release(tmp_path / "jdk-25.0.1", "25.0.1")
    warn = sm.java_warning(sm.load_config(config_factory(java_path=str(old))))
    assert "Java 8" in warn and "25" in warn
    assert sm.java_warning(sm.load_config(config_factory(java_path=str(new)))) is None
    gone = sm.load_config(config_factory(java_path=str(tmp_path / "nope" / "java.exe")))
    assert sm.java_warning(gone) is None


def test_startup_checks_warn_about_old_java(config_factory, tmp_path):
    old = _java_home_with_release(tmp_path / "jre1.8.0_361", "1.8.0_361")
    events = sm.EventBus()
    sm.post_startup_checks(sm.load_config(config_factory(java_path=str(old))), events)
    assert any(e.kind == "warn" and "Java 8" in e.message for e in events.drain())
