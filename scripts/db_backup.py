#!/usr/bin/env python3
"""Backups of the Pi's german.db (issue #69).  See docs/PI_HOSTING.md.

Runs with the Pi's own python3 (standard library only), outside Docker:

  On pi5-homelab-01 (primary):
    db_backup.py backup                  # snapshot + integrity check + retention (nightly timer)
    db_backup.py status                  # newest snapshot, age, off-Pi receipt; exit 1 if not ok
    db_backup.py list
    db_backup.py restore SNAPSHOT DEST   # verify, then write to DEST (must not exist)
    db_backup.py channel                 # forced command of the second Pi's key only

  On pi5-homelab-02 (second copy):
    db_backup.py pull --host jae@192.168.68.108 --key ~/.ssh/KEY --known-hosts FILE

Prints file names, sizes and results only; never vocab or answers.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from german_pipeline import backup  # noqa: E402

HOME = Path.home()
DEFAULT_DB = HOME / "language_learning-data" / "german.db"
DEFAULT_DIR = HOME / "language_learning-backups"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dir", type=Path, default=DEFAULT_DIR, help=f"snapshot folder (default {DEFAULT_DIR})")
    p.add_argument("--keep-days", type=int, default=backup.DEFAULT_KEEP_DAYS)
    sub = p.add_subparsers(dest="action", required=True)
    b = sub.add_parser("backup", help="snapshot + check + retention")
    b.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub.add_parser("status", help="newest snapshot and off-Pi receipt")
    sub.add_parser("list", help="all snapshots")
    r = sub.add_parser("restore", help="verify a snapshot and write it to a new file")
    r.add_argument("snapshot", type=Path)
    r.add_argument("dest", type=Path)
    sub.add_parser("channel", help="restricted SSH channel for the second Pi")
    pl = sub.add_parser("pull", help="fetch the newest snapshot from the primary")
    pl.add_argument("--host", required=True, help="user@address of the primary")
    pl.add_argument("--key", type=Path, required=True)
    pl.add_argument("--known-hosts", type=Path, required=True)
    a = p.parse_args(argv)

    try:
        if a.action == "backup":
            before = backup.list_snapshots(a.dir)
            receipt = backup.read_receipt(a.dir) or {}
            snap = backup.snapshot(a.db, a.dir)
            removed = backup.prune(a.dir, a.keep_days)
            print(f"Snapshot {snap.name} ({backup.human_size(snap.path.stat().st_size)}) "
                  f"passed the integrity check.")
            print(f"Retention ({a.keep_days} days): removed {len(removed)}"
                  + (f" ({', '.join(removed)})" if removed else "") + ".")
            if before:
                prev = before[-1].name
                print(f"Off-Pi copy of the previous snapshot {prev}: "
                      + ("confirmed." if receipt.get("name") == prev
                         else "MISSING - check the pull timer on the second Pi."))
            return 0
        if a.action == "status":
            ok, lines = backup.status(a.dir)
            print("\n".join(lines))
            return 0 if ok else 1
        if a.action == "list":
            for s in backup.list_snapshots(a.dir):
                print(f"{s.name}  {backup.human_size(s.path.stat().st_size)}")
            return 0
        if a.action == "restore":
            snap = a.snapshot if a.snapshot.is_absolute() or a.snapshot.exists() else a.dir / a.snapshot
            digest = backup.restore(snap, a.dest)
            print(f"Restored {snap.name} (sha256 {digest[:12]}…) to {a.dest}; integrity check passed.")
            return 0
        if a.action == "channel":
            return backup.channel(os.environ.get("SSH_ORIGINAL_COMMAND", ""), a.dir, sys.stdout.buffer)
        if a.action == "pull":
            ssh = ["ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                   "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={a.known_hosts}",
                   "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
                   "-o", "ServerAliveCountMax=3", "-i", str(a.key), a.host]
            result, removed = backup.pull(backup.ssh_runner(ssh), a.dir, a.keep_days)
            print(f"Off-Pi copy: {result}; receipt recorded on the primary.")
            print(f"Retention ({a.keep_days} days): removed {len(removed)}.")
            return 0
    except (backup.BackupError, OSError) as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
