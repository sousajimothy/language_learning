"""
german_pipeline.backup
~~~~~~~~~~~~~~~~~~~~~~
Snapshots of the live ``german.db`` on the Pi, their retention, the off-Pi
copy to the second Pi and restore (issue #69).  Standard library only, so it
runs with the Pi's own ``python3`` outside the container
(``scripts/db_backup.py``; see ``docs/PI_HOSTING.md``).

* **Snapshot** — SQLite's online backup API, safe while the API is serving
  answers (never a plain file copy of a live DB).  Written to a ``.partial``
  file, checked with ``PRAGMA integrity_check``, flushed to disk and only
  then renamed to ``german_YYYY-MM-DD_HHMMSS.db`` with a ``.sha256``
  manifest beside it.
* **Retention** — snapshots older than *keep_days* are removed; the newest
  snapshot is never removed, however old.
* **Off-Pi copy** — the second Pi *pulls* (as the movement-journal backups
  do): its key is locked on the primary by ``authorized_keys`` to
  :func:`channel`, which can only describe the newest snapshot, send a
  snapshot and record a receipt.  The primary holds no credential for the
  second Pi.  :func:`pull` runs there; :func:`status` on the primary says
  whether the newest snapshot has been confirmed off-Pi.
* **Restore** — :func:`restore` verifies a snapshot and writes it to a new
  file; it never overwrites one.

Output is operational metadata only: file names, sizes, checksums and
results.  Never vocab or answers.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Callable, Optional, Sequence

#: Snapshot file names: ``german_2026-11-29_030012.db``.
NAME_RE = re.compile(r"^german_(\d{4}-\d{2}-\d{2})_(\d{6})\.db$")
PARTIAL = ".partial"
RECEIPT = "offsite-receipt.json"
DEFAULT_KEEP_DAYS = 14
#: The status command warns when the newest snapshot is older than this.
STALE_AFTER = timedelta(hours=26)
_CHUNK = 1 << 20


class BackupError(RuntimeError):
    """A snapshot, copy or restore did not pass its checks."""


@dataclass(frozen=True)
class Snapshot:
    path: Path
    taken: datetime          # local time from the file name

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def day(self) -> date:
        return self.taken.date()

    @property
    def manifest(self) -> Path:
        return self.path.with_name(self.path.name + ".sha256")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def integrity_ok(path: Path) -> bool:
    """``PRAGMA integrity_check`` on *path*, opened read-only."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = con.execute("PRAGMA integrity_check").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return False
    return rows == [("ok",)]


def _fsync(path: Path) -> None:
    with open(path, "rb+") as f:      # Windows cannot fsync a read-only handle
        os.fsync(f.fileno())


def _fsync_dir(folder: Path) -> None:
    if os.name != "posix":
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _private_dir(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def _finish(partial: Path, final: Path, digest: str) -> None:
    """Flush *partial*, write its manifest and rename it into place."""
    os.chmod(partial, 0o600)
    _fsync(partial)
    manifest = final.with_name(final.name + ".sha256")
    tmp = manifest.with_name(manifest.name + PARTIAL)
    tmp.write_text(f"{digest}  {final.name}\n", encoding="ascii")
    os.chmod(tmp, 0o600)
    os.replace(partial, final)
    os.replace(tmp, manifest)
    _fsync_dir(final.parent)


def read_manifest(snap: Snapshot) -> Optional[str]:
    try:
        text = snap.manifest.read_text(encoding="ascii").split()
    except OSError:
        return None
    return text[0] if len(text) == 2 and text[1] == snap.name else None


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


# ---------------------------------------------------------------------------
# Snapshots and retention
# ---------------------------------------------------------------------------

def list_snapshots(folder: Path) -> list[Snapshot]:
    """Finished snapshots in *folder*, oldest first."""
    out = []
    if folder.is_dir():
        for p in folder.iterdir():
            m = NAME_RE.match(p.name)
            if m and p.is_file():
                taken = datetime.strptime(f"{m[1]}_{m[2]}", "%Y-%m-%d_%H%M%S")
                out.append(Snapshot(p, taken))
    return sorted(out, key=lambda s: (s.taken, s.name))


def snapshot(db: Path, folder: Path, now: Optional[datetime] = None) -> Snapshot:
    """Take a consistent snapshot of *db* into *folder* (online backup)."""
    db = Path(db)
    if not db.is_file():
        raise BackupError(f"Database not found: {db}")
    folder = _private_dir(Path(folder))
    now = now or datetime.now()
    name = f"german_{now:%Y-%m-%d_%H%M%S}.db"
    final = folder / name
    if final.exists():
        raise BackupError(f"Snapshot already exists: {name}")
    partial = folder / (name + PARTIAL)
    partial.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        dst = sqlite3.connect(partial)
        try:
            src.backup(dst)          # one step: a consistent copy even while the API writes
        finally:
            dst.close()
    finally:
        src.close()
    if not integrity_ok(partial):
        partial.unlink(missing_ok=True)
        raise BackupError(f"Snapshot failed the integrity check: {name}")
    _finish(partial, final, sha256_file(partial))
    return Snapshot(final, now.replace(microsecond=0))


def verify(snap: Snapshot) -> str:
    """Check *snap* against its manifest and with ``integrity_check``."""
    expected = read_manifest(snap)
    if expected is None:
        raise BackupError(f"Missing or malformed manifest: {snap.manifest.name}")
    if sha256_file(snap.path) != expected:
        raise BackupError(f"Checksum mismatch: {snap.name}")
    if not integrity_ok(snap.path):
        raise BackupError(f"Integrity check failed: {snap.name}")
    return expected


def prune(folder: Path, keep_days: int = DEFAULT_KEEP_DAYS,
          today: Optional[date] = None) -> list[str]:
    """Remove snapshots taken before ``today - keep_days``.  The newest
    snapshot is always kept.  Returns the removed names."""
    if keep_days < 1:
        raise ValueError("keep_days must be at least 1")
    today = today or date.today()
    cutoff = today - timedelta(days=keep_days)
    snaps = list_snapshots(Path(folder))
    removed = []
    for snap in snaps[:-1]:                      # never the newest
        if snap.day < cutoff:
            snap.path.unlink(missing_ok=True)
            snap.manifest.unlink(missing_ok=True)
            removed.append(snap.name)
    # Leftovers of interrupted runs.
    for p in Path(folder).glob(f"*{PARTIAL}") if Path(folder).is_dir() else []:
        try:
            if datetime.now().timestamp() - p.stat().st_mtime > 86400:
                p.unlink()
        except OSError:
            pass
    return removed


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def read_receipt(folder: Path) -> Optional[dict]:
    try:
        data = json.loads((Path(folder) / RECEIPT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def status(folder: Path, now: Optional[datetime] = None) -> tuple[bool, list[str]]:
    """``(ok, lines)``: the newest snapshot, its age, and whether it was
    confirmed off-Pi.  Not ok when there is no snapshot, the newest is
    stale, or the off-Pi copy lags behind."""
    now = now or datetime.now()
    snaps = list_snapshots(Path(folder))
    if not snaps:
        return False, ["No snapshots yet."]
    newest = snaps[-1]
    age = now - newest.taken
    ok = age <= STALE_AFTER
    lines = [
        f"Snapshots: {len(snaps)} ({human_size(sum(s.path.stat().st_size for s in snaps))}), "
        f"oldest {snaps[0].name}",
        f"Newest: {newest.name} ({human_size(newest.path.stat().st_size)}), "
        f"{_age(age)} old" + ("" if ok else " — STALE, check the backup timer"),
    ]
    receipt = read_receipt(folder)
    if receipt is None:
        lines.append("Off-Pi copy: none confirmed yet")
        ok = False
    elif receipt.get("name") == newest.name and receipt.get("sha256") == read_manifest(newest):
        lines.append(f"Off-Pi copy: newest confirmed at {receipt.get('received_at', '?')}")
    else:
        lines.append(f"Off-Pi copy: MISSING for the newest; last confirmed "
                     f"{receipt.get('name', '?')} at {receipt.get('received_at', '?')}")
        ok = False
    return ok, lines


def _age(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    return f"{hours:.0f} h" if hours < 48 else f"{hours / 24:.0f} days"


# ---------------------------------------------------------------------------
# Off-Pi copy: restricted channel on the primary, pull on the second Pi
# ---------------------------------------------------------------------------

def channel(command: str, folder: Path, out: BinaryIO) -> int:
    """Serve one request from the second Pi's restricted key
    (``$SSH_ORIGINAL_COMMAND``):

    * ``latest`` — JSON ``{"name", "size", "sha256"}`` of the newest snapshot
    * ``get NAME`` — the bytes of snapshot NAME
    * ``ack NAME SHA256`` — record that NAME arrived intact (the receipt
      :func:`status` reads)

    Anything else is refused.  Returns the exit code.
    """
    folder = Path(folder)
    try:
        args = shlex.split(command or "")
    except ValueError:
        args = []
    if args == ["latest"]:
        snaps = list_snapshots(folder)
        if not snaps:
            return _refuse("no snapshot")
        newest = snaps[-1]
        digest = read_manifest(newest)
        if digest is None:
            return _refuse("newest snapshot has no manifest")
        out.write(json.dumps({"name": newest.name, "size": newest.path.stat().st_size,
                              "sha256": digest}).encode() + b"\n")
        return 0
    if len(args) == 2 and args[0] == "get":
        snap = _named(folder, args[1])
        if snap is None:
            return _refuse("unknown snapshot")
        with open(snap.path, "rb") as f:
            for chunk in iter(lambda: f.read(_CHUNK), b""):
                out.write(chunk)
        return 0
    if len(args) == 3 and args[0] == "ack":
        snap = _named(folder, args[1])
        if snap is None or not re.fullmatch(r"[0-9a-f]{64}", args[2]) \
                or read_manifest(snap) != args[2]:
            return _refuse("receipt does not match a snapshot")
        receipt = {"name": snap.name, "sha256": args[2],
                   "received_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}
        tmp = folder / (RECEIPT + PARTIAL)
        tmp.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
        os.replace(tmp, folder / RECEIPT)
        return 0
    return _refuse("command not allowed")


def _named(folder: Path, name: str) -> Optional[Snapshot]:
    if not NAME_RE.match(name):
        return None
    for snap in list_snapshots(folder):
        if snap.name == name:
            return snap
    return None


def _refuse(why: str) -> int:
    print(f"refused: {why}", file=sys.stderr)
    return 2


#: ``run(args, stdout=file or None) -> (returncode, stdout bytes)`` — swapped in tests.
Runner = Callable[[Sequence[str], Optional[BinaryIO]], tuple[int, bytes]]


def ssh_runner(ssh_base: Sequence[str], timeout: int = 300) -> Runner:
    def run(remote_args: Sequence[str], stdout: Optional[BinaryIO] = None) -> tuple[int, bytes]:
        cmd = [*ssh_base, " ".join(shlex.quote(a) for a in remote_args)]
        if stdout is None:
            r = subprocess.run(cmd, capture_output=True, timeout=timeout)
            return r.returncode, r.stdout
        r = subprocess.run(cmd, stdout=stdout, stderr=subprocess.PIPE, timeout=timeout)
        return r.returncode, b""
    return run


def pull(run: Runner, folder: Path, keep_days: int = DEFAULT_KEEP_DAYS,
         today: Optional[date] = None) -> tuple[str, list[str]]:
    """Fetch the primary's newest snapshot into *folder* if it is not there
    yet, verify it, acknowledge it and apply retention.

    Returns ``(result, removed)`` with result ``"copied NAME"`` or
    ``"up to date NAME"``.  Raises :class:`BackupError` on any failure; a
    bad download is deleted, earlier snapshots are untouched.
    """
    folder = _private_dir(Path(folder))
    code, raw = run(["latest"], None)
    if code != 0:
        raise BackupError(f"Primary did not describe its newest snapshot (exit {code}).")
    try:
        info = json.loads(raw.decode("utf-8"))
        name, sha, size = info["name"], info["sha256"], int(info["size"])
    except (ValueError, KeyError, TypeError):
        raise BackupError("Primary sent an unreadable description.")
    if not NAME_RE.match(name) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise BackupError("Primary sent an invalid snapshot name or checksum.")

    final = folder / name
    have = _named(folder, name)
    if have is not None and read_manifest(have) == sha and sha256_file(have.path) == sha:
        result = f"up to date {name}"
    else:
        partial = folder / (name + PARTIAL)
        try:
            with open(partial, "wb") as f:
                code, _ = run(["get", name], f)
            if code != 0:
                raise BackupError(f"Download of {name} failed (exit {code}).")
            if partial.stat().st_size != size or sha256_file(partial) != sha:
                raise BackupError(f"Checksum mismatch for {name}; download discarded.")
            if not integrity_ok(partial):
                raise BackupError(f"{name} failed the integrity check; download discarded.")
            _finish(partial, final, sha)
        finally:
            partial.unlink(missing_ok=True)
        result = f"copied {name}"

    code, _ = run(["ack", name, sha], None)
    if code != 0:
        raise BackupError(f"Copied {name}, but the primary did not record the receipt (exit {code}).")
    return result, prune(folder, keep_days, today)


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------

def restore(snap_path: Path, dest: Path) -> str:
    """Verify the snapshot at *snap_path* and write it to *dest*, which must
    not exist yet.  Returns the snapshot's checksum."""
    snap_path, dest = Path(snap_path), Path(dest)
    m = NAME_RE.match(snap_path.name)
    if not m or not snap_path.is_file():
        raise BackupError(f"Not a snapshot: {snap_path.name}")
    snap = Snapshot(snap_path, datetime.strptime(f"{m[1]}_{m[2]}", "%Y-%m-%d_%H%M%S"))
    digest = verify(snap)
    if dest.exists():
        raise BackupError(f"Destination exists, refusing to overwrite: {dest}")
    partial = dest.with_name(dest.name + PARTIAL)
    partial.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{snap_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(partial)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    if not integrity_ok(partial):
        partial.unlink(missing_ok=True)
        raise BackupError("Restored copy failed the integrity check.")
    os.chmod(partial, 0o600)
    _fsync(partial)
    os.replace(partial, dest)
    _fsync_dir(dest.parent)
    return digest
