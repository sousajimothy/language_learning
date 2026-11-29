"""Tests for the Pi backups (issue #69): snapshot, retention, off-Pi pull,
status and restore.  Temporary DBs only."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import backup, storage

sys.path.insert(0, str(ROOT / "scripts"))
import db_backup  # noqa: E402


def _make_db(path: Path, attempts: int = 3) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (1, 'Hund', 'dog', 'pipeline:t')")
    for _ in range(attempts):
        storage.record_attempt(con, vocab_id=1, drill_type="en_to_de", prompt="dog",
                               user_answer="Hund", is_correct=True, error_tags="", latency_ms=None)
    con.commit()
    con.close()
    return path


def _count(path: Path, table: str = "attempts") -> int:
    con = sqlite3.connect(path)
    try:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        con.close()


@pytest.fixture
def db(tmp_path):
    (tmp_path / "data").mkdir()
    return _make_db(tmp_path / "data" / "german.db")


@pytest.fixture
def snaps(tmp_path):
    return tmp_path / "backups"


def _snap_at(db, folder, when: datetime) -> backup.Snapshot:
    return backup.snapshot(db, folder, now=when)


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------

def test_snapshot_is_checked_and_has_a_manifest(db, snaps):
    snap = backup.snapshot(db, snaps, now=datetime(2026, 11, 29, 3, 0, 12))
    assert snap.name == "german_2026-11-29_030012.db"
    assert snap.path.is_file() and snap.manifest.is_file()
    assert backup.verify(snap) == backup.sha256_file(snap.path)
    assert _count(snap.path) == 3
    assert not list(snaps.glob("*.partial"))
    if os.name == "posix":
        assert (snaps.stat().st_mode & 0o777) == 0o700
        assert (snap.path.stat().st_mode & 0o777) == 0o600


def test_snapshot_while_the_app_is_writing_has_only_committed_answers(db, snaps):
    writer = storage.connect(db)
    try:
        storage.record_attempt(writer, vocab_id=1, drill_type="en_to_de", prompt="dog",
                               user_answer="Hund", is_correct=True, error_tags="", latency_ms=None)
        writer.commit()                                   # answer 4: committed
        writer.execute("BEGIN IMMEDIATE")                 # answer 5: still in flight
        writer.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, ts) "
                       "VALUES (1, 'en_to_de', 'dog', 'x', 0, '2026-11-29T00:00:00+00:00')")
        snap = backup.snapshot(db, snaps)
        writer.commit()
    finally:
        writer.close()
    assert backup.integrity_ok(snap.path)
    assert _count(snap.path) == 4 and _count(db) == 5


def test_snapshot_of_a_missing_db_fails_without_creating_one(tmp_path, snaps):
    with pytest.raises(backup.BackupError, match="not found"):
        backup.snapshot(tmp_path / "nope.db", snaps)
    assert not (tmp_path / "nope.db").exists()


def test_two_snapshots_in_the_same_second_do_not_overwrite(db, snaps):
    t = datetime(2026, 11, 29, 3, 0, 0)
    backup.snapshot(db, snaps, now=t)
    with pytest.raises(backup.BackupError, match="already exists"):
        backup.snapshot(db, snaps, now=t)


def test_verify_detects_a_changed_snapshot(db, snaps):
    snap = backup.snapshot(db, snaps)
    data = bytearray(snap.path.read_bytes())
    data[200] ^= 0xFF
    snap.path.write_bytes(bytes(data))
    with pytest.raises(backup.BackupError, match="Checksum"):
        backup.verify(snap)


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------

def test_prune_removes_old_snapshots_and_keeps_recent(db, snaps):
    today = date(2026, 11, 29)
    for days_ago in (30, 15, 14, 3, 0):
        _snap_at(db, snaps, datetime.combine(today - timedelta(days=days_ago), datetime.min.time())
                 .replace(hour=3))
    removed = backup.prune(snaps, keep_days=14, today=today)
    assert removed == ["german_2026-10-30_030000.db", "german_2026-11-14_030000.db"]
    left = [s.name for s in backup.list_snapshots(snaps)]
    assert left == ["german_2026-11-15_030000.db", "german_2026-11-26_030000.db",
                    "german_2026-11-29_030000.db"]
    assert all(s.manifest.exists() for s in backup.list_snapshots(snaps))
    assert len(list(snaps.glob("*.sha256"))) == 3


def test_prune_never_removes_the_newest_snapshot(db, snaps):
    _snap_at(db, snaps, datetime(2026, 1, 1, 3, 0))
    _snap_at(db, snaps, datetime(2026, 1, 2, 3, 0))
    removed = backup.prune(snaps, keep_days=14, today=date(2026, 11, 29))
    assert removed == ["german_2026-01-01_030000.db"]
    assert [s.name for s in backup.list_snapshots(snaps)] == ["german_2026-01-02_030000.db"]


def test_prune_ignores_unrelated_files_and_rejects_zero_days(db, snaps):
    _snap_at(db, snaps, datetime(2026, 1, 1, 3, 0))
    (snaps / "notes.txt").write_text("keep me")
    backup.prune(snaps, keep_days=1, today=date(2026, 11, 29))
    assert (snaps / "notes.txt").exists()
    with pytest.raises(ValueError):
        backup.prune(snaps, keep_days=0)


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def test_status_without_snapshots_is_not_ok(snaps):
    ok, lines = backup.status(snaps)
    assert not ok and lines == ["No snapshots yet."]


def test_status_reports_age_and_off_pi_receipt(db, snaps):
    now = datetime(2026, 11, 29, 9, 0)
    snap = _snap_at(db, snaps, datetime(2026, 11, 29, 3, 0))
    ok, lines = backup.status(snaps, now=now)
    assert not ok and "none confirmed" in lines[-1]
    assert backup.channel(f"ack {snap.name} {backup.read_manifest(snap)}", snaps, io.BytesIO()) == 0
    ok, lines = backup.status(snaps, now=now)
    assert ok and "newest confirmed" in lines[-1] and "6 h old" in lines[1]
    # A new snapshot that has not been pulled yet.
    _snap_at(db, snaps, datetime(2026, 11, 30, 3, 0))
    ok, lines = backup.status(snaps, now=datetime(2026, 11, 30, 9, 0))
    assert not ok and "MISSING" in lines[-1] and snap.name in lines[-1]
    # Stale: no snapshot for two days.
    ok, lines = backup.status(snaps, now=datetime(2026, 12, 2, 9, 0))
    assert not ok and "STALE" in lines[1]


def test_status_never_prints_db_contents(db, snaps):
    _snap_at(db, snaps, datetime(2026, 11, 29, 3, 0))
    _, lines = backup.status(snaps, now=datetime(2026, 11, 29, 4, 0))
    assert "Hund" not in "\n".join(lines) and "dog" not in "\n".join(lines)


# ---------------------------------------------------------------------------
# Restricted channel + pull
# ---------------------------------------------------------------------------

def test_channel_serves_latest_and_get_and_refuses_the_rest(db, snaps):
    _snap_at(db, snaps, datetime(2026, 11, 28, 3, 0))
    snap = _snap_at(db, snaps, datetime(2026, 11, 29, 3, 0))
    out = io.BytesIO()
    assert backup.channel("latest", snaps, out) == 0
    info = json.loads(out.getvalue())
    assert info == {"name": snap.name, "size": snap.path.stat().st_size,
                    "sha256": backup.read_manifest(snap)}
    out = io.BytesIO()
    assert backup.channel(f"get {snap.name}", snaps, out) == 0
    assert out.getvalue() == snap.path.read_bytes()
    for bad in ("", "ls", "get ../data/german.db", f"get {snap.name}.sha256", "get /etc/passwd",
                f"latest; rm {snap.name}", f"ack {snap.name} {'0' * 64}", f"ack {snap.name} xyz",
                "rm -rf /"):
        assert backup.channel(bad, snaps, io.BytesIO()) == 2, bad
    assert not (snaps / backup.RECEIPT).exists()


def _runner(primary: Path, tamper: bool = False, fail_ack: bool = False):
    """A Runner that talks to :func:`backup.channel` in-process."""
    def run(args, stdout=None):
        if fail_ack and args[0] == "ack":
            return 255, b""
        buf = io.BytesIO()
        code = backup.channel(" ".join(args), primary, buf)
        data = buf.getvalue()
        if tamper and args[0] == "get":
            data = data[:100] + bytes([data[100] ^ 0xFF]) + data[101:]
        if stdout is None:
            return code, data
        stdout.write(data)
        return code, b""
    return run


def test_pull_copies_verifies_acks_and_is_idempotent(db, tmp_path, snaps):
    snap = _snap_at(db, snaps, datetime(2026, 11, 29, 3, 0))
    second = tmp_path / "second"
    result, removed = backup.pull(_runner(snaps), second, today=date(2026, 11, 29))
    assert result == f"copied {snap.name}" and removed == []
    copy = backup.list_snapshots(second)[0]
    assert copy.name == snap.name and backup.verify(copy) == backup.read_manifest(snap)
    assert backup.read_receipt(snaps)["name"] == snap.name
    result, _ = backup.pull(_runner(snaps), second, today=date(2026, 11, 29))
    assert result == f"up to date {snap.name}"
    assert len(backup.list_snapshots(second)) == 1


def test_pull_applies_retention_on_the_second_pi(db, tmp_path, snaps):
    second = tmp_path / "second"
    for d in (1, 20, 29):
        _snap_at(db, snaps, datetime(2026, 11, d, 3, 0))
        backup.pull(_runner(snaps), second, keep_days=14, today=date(2026, 11, d))
    assert [s.name for s in backup.list_snapshots(second)] == \
        ["german_2026-11-20_030000.db", "german_2026-11-29_030000.db"]


def test_a_corrupted_transfer_is_reported_and_discarded(db, tmp_path, snaps):
    second = tmp_path / "second"
    _snap_at(db, snaps, datetime(2026, 11, 28, 3, 0))
    backup.pull(_runner(snaps), second)
    _snap_at(db, snaps, datetime(2026, 11, 29, 3, 0))
    with pytest.raises(backup.BackupError, match="Checksum mismatch"):
        backup.pull(_runner(snaps, tamper=True), second)
    assert [s.name for s in backup.list_snapshots(second)] == ["german_2026-11-28_030000.db"]
    assert not list(second.glob("*.partial"))
    assert backup.read_receipt(snaps)["name"] == "german_2026-11-28_030000.db"
    ok, lines = backup.status(snaps, now=datetime(2026, 11, 29, 4, 0))
    assert not ok and "MISSING" in lines[-1]


def test_a_failed_receipt_is_reported(db, tmp_path, snaps):
    _snap_at(db, snaps, datetime(2026, 11, 29, 3, 0))
    with pytest.raises(backup.BackupError, match="receipt"):
        backup.pull(_runner(snaps, fail_ack=True), tmp_path / "second")


def test_pull_reports_a_primary_without_snapshots(tmp_path, snaps):
    with pytest.raises(backup.BackupError, match="newest snapshot"):
        backup.pull(_runner(snaps), tmp_path / "second")


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------

def test_restore_writes_a_new_checked_db_and_never_overwrites(db, tmp_path, snaps):
    snap = backup.snapshot(db, snaps)
    dest = tmp_path / "restored" / "german.db"
    dest.parent.mkdir()
    assert backup.restore(snap.path, dest) == backup.read_manifest(snap)
    assert backup.integrity_ok(dest) and _count(dest) == 3
    with pytest.raises(backup.BackupError, match="refusing to overwrite"):
        backup.restore(snap.path, dest)


def test_restore_refuses_a_damaged_snapshot(db, tmp_path, snaps):
    snap = backup.snapshot(db, snaps)
    snap.manifest.write_text("0" * 64 + f"  {snap.name}\n")
    with pytest.raises(backup.BackupError, match="Checksum"):
        backup.restore(snap.path, tmp_path / "out.db")
    assert not (tmp_path / "out.db").exists()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_backup_status_and_restore(db, tmp_path, snaps, capsys):
    assert db_backup.main(["--dir", str(snaps), "backup", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "passed the integrity check" in out and "removed 0" in out
    assert db_backup.main(["--dir", str(snaps), "status"]) == 1      # not pulled off-Pi yet
    assert "none confirmed" in capsys.readouterr().out
    name = backup.list_snapshots(snaps)[0].name
    dest = tmp_path / "r.db"
    assert db_backup.main(["--dir", str(snaps), "restore", name, str(dest)]) == 0
    assert dest.exists()
    assert db_backup.main(["--dir", str(snaps), "restore", name, str(dest)]) == 1
    assert "FAILED" in capsys.readouterr().err


def test_cli_channel_reads_the_forced_command(db, snaps, monkeypatch, capsysbinary):
    backup.snapshot(db, snaps)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "latest")
    assert db_backup.main(["--dir", str(snaps), "channel"]) == 0
    assert json.loads(capsysbinary.readouterr().out)["name"].startswith("german_")
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "cat /etc/passwd")
    assert db_backup.main(["--dir", str(snaps), "channel"]) == 2
