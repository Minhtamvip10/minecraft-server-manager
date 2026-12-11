"""Task 4 tests: backup filesystem pipeline (scan, copy, zip, verify, rotate)."""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path, PurePosixPath

import pytest

import server_manager as sm


@pytest.fixture
def cfg(config_factory):
    return sm.load_config(config_factory())


def _rels(files):
    return {str(rel) for _, rel, _ in files}


def test_timestamp_format():
    assert sm.make_timestamp(datetime(2026, 12, 11, 17, 5, 0)) == "2026-12-11_17-05-00"


def test_exclusions(cfg, server_dir):
    (server_dir / "crash-reports").mkdir()
    (server_dir / "crash-reports" / "c.txt").write_text("x")
    (server_dir / "a" / "b").mkdir(parents=True)
    (server_dir / "a" / "b" / "Thumbs.db").write_text("x")
    rels = _rels(sm.scan_tree(server_dir, cfg))
    for gone in ("logs/latest.log", ".fabric/x.jar", "world/session.lock",
                 "crash-reports/c.txt", "a/b/Thumbs.db"):
        assert gone not in rels, gone
    for kept in ("config/logs/keep.json", "mods/a.jar", "world/region/r.0.0.mca",
                 "server.properties", "world/level.dat"):
        assert kept in rels, kept
    assert sm.is_excluded(PurePosixPath("logs"), True, cfg)
    assert not sm.is_excluded(PurePosixPath("config/logs"), True, cfg)


def _snapshot_and_zip(cfg, server_dir, tmp_path):
    files = sm.scan_tree(server_dir, cfg)
    snap = tmp_path / "snap"
    count, size = sm.snapshot_copy(files, snap, lambda: False, lambda phase, f: None)
    zpath = tmp_path / "out.zip"
    sm.zip_snapshot(snap, zpath, 6, lambda phase, f: None)
    return files, count, size, zpath


def test_snapshot_zip_verify_roundtrip(cfg, server_dir, tmp_path):
    files, count, size, zpath = _snapshot_and_zip(cfg, server_dir, tmp_path)
    assert count == len(files)
    assert size == sum(s for _, _, s in files)
    import zipfile
    names = zipfile.ZipFile(zpath).namelist()
    assert "world/level.dat" in names
    assert not any(n.startswith("logs/") for n in names)
    sm.verify_zip(zpath, count, size, "world")


def test_verify_detects_corruption(cfg, server_dir, tmp_path):
    (server_dir / "world" / "region" / "r.1.1.mca").write_bytes(os.urandom(64 * 1024))
    _, count, size, zpath = _snapshot_and_zip(cfg, server_dir, tmp_path)
    data = bytearray(zpath.read_bytes())
    mid = len(data) // 2
    data[mid:mid + 64] = b"\xff" * 64
    zpath.write_bytes(bytes(data))
    with pytest.raises(sm.BackupError):
        sm.verify_zip(zpath, count, size, "world")


def test_verify_detects_wrong_count(cfg, server_dir, tmp_path):
    _, count, size, zpath = _snapshot_and_zip(cfg, server_dir, tmp_path)
    with pytest.raises(sm.BackupError):
        sm.verify_zip(zpath, count + 1, size, "world")


def test_verify_requires_level_dat(cfg, server_dir, tmp_path):
    (server_dir / "world" / "level.dat").unlink()
    _, count, size, zpath = _snapshot_and_zip(cfg, server_dir, tmp_path)
    with pytest.raises(sm.BackupError) as exc:
        sm.verify_zip(zpath, count, size, "world")
    assert "level.dat" in str(exc.value)


def test_unreadable_file_fails_snapshot(cfg, server_dir, tmp_path, monkeypatch):
    real_copy = shutil.copy2

    def copy2(src, dst, *a, **k):
        if str(src).replace("\\", "/").endswith("mods/a.jar"):
            raise PermissionError(13, "The process cannot access the file")
        return real_copy(src, dst, *a, **k)

    monkeypatch.setattr(sm.shutil, "copy2", copy2)
    files = sm.scan_tree(server_dir, cfg)
    with pytest.raises(sm.BackupError) as exc:
        sm.snapshot_copy(files, tmp_path / "snap", lambda: False, lambda p, f: None)
    assert "mods/a.jar" in str(exc.value)


def test_snapshot_abort(cfg, server_dir, tmp_path):
    files = sm.scan_tree(server_dir, cfg)
    with pytest.raises(sm.BackupError) as exc:
        sm.snapshot_copy(files, tmp_path / "snap", lambda: True, lambda p, f: None)
    assert "aborted" in str(exc.value)


def _make_backup(root: Path, name: str, verified=True, zip_name="SV1-backups.zip"):
    d = root / name
    d.mkdir(parents=True)
    (d / zip_name).write_bytes(b"zip")
    (d / sm.BACKUP_INFO_NAME).write_text(json.dumps({
        "verified": verified, "created": name, "trigger": "manual", "mode": "offline",
        "size_bytes": 3, "file_count": 1}))
    return d


def test_rotate_keeps_newest_5(tmp_path):
    root = tmp_path / "backups"
    names = [f"2026-12-1{i}_10-00-00" for i in range(7)]
    for n in names:
        _make_backup(root, n)
    _make_backup(root, "2026-12-01_09-00-00", verified=False)
    (root / ".tmp-x").mkdir()
    deleted = sm.rotate_backups(root, 5, "SV1-backups.zip")
    assert sorted(deleted) == names[:2]
    left = sorted(p.name for p in root.iterdir())
    assert left == sorted(names[2:] + ["2026-12-01_09-00-00", ".tmp-x"])


def test_list_backups_newest_first(tmp_path):
    root = tmp_path / "backups"
    _make_backup(root, "2026-12-10_10-00-00")
    _make_backup(root, "2026-12-11_10-00-00")
    infos = sm.list_backups(root, "SV1-backups.zip")
    assert [i.name for i in infos] == ["2026-12-11_10-00-00", "2026-12-10_10-00-00"]
    assert infos[0].verified is True and infos[0].trigger == "manual"
    assert sm.list_backups(tmp_path / "missing", "SV1-backups.zip") == []


def test_cleanup_stale_tmp(tmp_path):
    root = tmp_path / "backups"
    _make_backup(root, "2026-12-11_10-00-00")
    (root / ".tmp-2026-12-11_11-00-00" / "snapshot").mkdir(parents=True)
    removed = sm.cleanup_stale_tmp(root)
    assert removed == [".tmp-2026-12-11_11-00-00"]
    assert [p.name for p in root.iterdir()] == ["2026-12-11_10-00-00"]


def test_disk_space_check(tmp_path, monkeypatch):
    from collections import namedtuple
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(sm.shutil, "disk_usage", lambda p: Usage(100 << 30, 99 << 30, 1 << 30))
    with pytest.raises(sm.BackupError) as exc:
        sm.check_disk_space(2 << 30, tmp_path / "backups" / "not-yet")
    assert "GB" in str(exc.value)
    monkeypatch.setattr(sm.shutil, "disk_usage", lambda p: Usage(100 << 30, 0, 100 << 30))
    sm.check_disk_space(2 << 30, tmp_path / "backups" / "not-yet")


def test_list_backups_skips_impossible_dates_and_bad_info(tmp_path):
    root = tmp_path / "backups"
    _make_backup(root, "2026-12-11_10-00-00")
    _make_backup(root, "2026-13-45_99-99-99")  # looks like a timestamp, isn't a date
    bad = _make_backup(root, "2026-12-11_11-00-00")
    (bad / sm.BACKUP_INFO_NAME).write_text(json.dumps({"verified": True, "file_count": "lots"}))
    names = [b.name for b in sm.list_backups(root, "SV1-backups.zip")]
    assert names == ["2026-12-11_11-00-00", "2026-12-11_10-00-00"]


def test_rotate_never_deletes_the_new_backup_after_the_clock_went_back(tmp_path):
    root = tmp_path / "backups"
    for i in range(5):
        _make_backup(root, f"2026-12-11_1{i}-00-00")
    new = "2026-12-11_09-30-00"  # clock moved back: the newest backup sorts oldest
    _make_backup(root, new)
    deleted = sm.rotate_backups(root, 5, "SV1-backups.zip", protect=new)
    assert new not in deleted and (root / new).exists()
    assert deleted == ["2026-12-11_10-00-00"]


def test_retention_uses_real_creation_time_after_the_clock_went_back(tmp_path):
    # DST fall-back: the backup made at "09:30" is really the newest (its info file
    # records the real UTC time); the next rotation must keep it and delete the
    # really-oldest one instead.
    root = tmp_path / "backups"
    real = {"2026-12-11_11-00-00": 100.0, "2026-12-11_12-00-00": 200.0,
            "2026-12-11_13-00-00": 300.0, "2026-12-11_14-00-00": 400.0,
            "2026-12-11_09-30-00": 500.0, "2026-12-11_09-45-00": 600.0}
    for name, epoch in real.items():
        d = _make_backup(root, name)
        info = json.loads((d / sm.BACKUP_INFO_NAME).read_text())
        info["created_epoch"] = epoch
        (d / sm.BACKUP_INFO_NAME).write_text(json.dumps(info))
    assert [b.name for b in sm.list_backups(root, "SV1-backups.zip")][:2] == \
        ["2026-12-11_09-45-00", "2026-12-11_09-30-00"]
    deleted = sm.rotate_backups(root, 5, "SV1-backups.zip", protect="2026-12-11_09-45-00")
    assert deleted == ["2026-12-11_11-00-00"]
