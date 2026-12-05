#!/usr/bin/env python3
"""Update the Pi to the latest ``main`` with one command (issue #70).

From the PC (PowerShell, in the repo folder)::

    micromamba run -n language_learning_env python scripts/deploy_pi.py

Over SSH (``pi5a`` by default) it:

1. checks the Pi's checkout: on ``main``, no local changes;
2. fetches ``origin/main`` and refuses anything but a fast-forward;
3. takes a snapshot of the DB (``scripts/db_backup.py backup``) and tags the
   running images as ``german-practice-{api,admin}:rollback``;
4. pulls (``--ff-only``) and builds the images while the old container keeps
   serving; a failed build resets the checkout to the previous commit;
5. recreates the stack and smoke-checks ``/health`` (must report the new
   commit), ``/app/`` and ``/queue`` on the Pi, Streamlit's health endpoint
   and the health of both containers;
6. reports the live commit, or exits non-zero with the rollback commands.

Standard library only.  It prints commit ids, step results and file names,
never secrets (``.env`` is never read) or DB contents.  See
docs/PI_HOSTING.md.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, Optional

DEFAULT_HOST = "pi5a"
DEFAULT_REPO = "~/language_learning"
DEFAULT_PORT = 8010
DEFAULT_ADMIN_PORT = 8011
SERVICES = ("api", "admin")
IMAGES = tuple(f"german-practice-{s}" for s in SERVICES)
CONTAINERS = tuple(f"german-practice-{s}-1" for s in SERVICES)
DEPLOY_LOG = "~/language_learning-deploy.log"

#: ``run(remote shell command) -> (exit code, text)``: stdout on success,
#: stdout+stderr on failure (so error tails show the cause).
Runner = Callable[[str], "tuple[int, str]"]

# Exit codes
OK, REFUSED, BUILD_FAILED, SMOKE_FAILED, UNREACHABLE = 0, 2, 3, 4, 5


class DeployError(Exception):
    def __init__(self, message: str, code: int, rollback: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.rollback = rollback


@dataclass
class Result:
    commit: str
    subject: str
    previous: str
    changed: bool


def ssh_runner(host: str, repo: str, timeout: int = 900) -> Runner:
    def run(cmd: str) -> tuple[int, str]:
        remote = f"cd {repo} && {cmd}"
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, remote],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "timed out"
        if r.returncode == 0:
            # stderr on success is noise for parsing: Tailscale SSH's
            # "additional check" banner, warnings. Keep it only for errors.
            return 0, r.stdout.strip()
        return r.returncode, (r.stdout + r.stderr).strip()
    return run


def _tail(text: str, n: int = 15) -> str:
    return "\n".join("    " + line for line in text.splitlines()[-n:])


def rollback_help(host: str, repo: str, previous: str, snapshot: Optional[str]) -> str:
    short = previous[:7]
    tags = "; ".join(f"docker tag {i}:rollback {i}:latest" for i in IMAGES)
    cmd = (f"cd {repo} && git reset -q --hard {short} && {tags}; "
           f"GIT_COMMIT={short} docker compose up -d --no-build")
    lines = [f"To roll back to {short} (the previous images are tagged :rollback):",
             f'    ssh {host} "{cmd}"']
    if snapshot:
        lines.append(f"If the new version changed the database, also restore the pre-deploy snapshot "
                     f"{snapshot} (docs/PI_HOSTING.md, Restore).")
    return "\n".join(lines)


def deploy(run: Runner, *, host: str = DEFAULT_HOST, repo: str = DEFAULT_REPO,
           port: int = DEFAULT_PORT, admin_port: int = DEFAULT_ADMIN_PORT,
           backup: bool = True, rebuild: bool = False,
           log: Callable[[str], None] = print, health_wait: int = 90,
           sleep: Callable[[float], None] = time.sleep) -> Result:
    """Run the deployment through *run*; raise :class:`DeployError` on any stop."""

    def must(cmd: str, what: str, code: int = REFUSED) -> str:
        rc, out = run(cmd)
        if rc != 0:
            raise DeployError(f"{what} (exit {rc}).\n{_tail(out)}", code)
        return out

    # 1. Checkout state
    log(f"1/6 Checking the checkout on {host}...")
    rc, out = run("git rev-parse --abbrev-ref HEAD && git status --porcelain")
    if rc == 255:
        raise DeployError(f"Cannot reach {host} over SSH.", UNREACHABLE)
    if rc != 0:
        raise DeployError(f"Cannot read the checkout at {repo} (exit {rc}).\n{_tail(out)}", REFUSED)
    branch, *dirty = out.splitlines()
    if branch.strip() != "main":
        raise DeployError(f"The Pi's checkout is on '{branch.strip()}', not main. Nothing changed.", REFUSED)
    if dirty:
        names = ", ".join(line[3:] for line in dirty[:5]) + (" ..." if len(dirty) > 5 else "")
        raise DeployError(f"The Pi's checkout has local changes ({len(dirty)}: {names}). "
                          "Inspect them on the Pi first; nothing was changed.", REFUSED)
    previous = must("git rev-parse HEAD", "Cannot read the current commit").strip()

    # 2. Fast-forward only
    log("2/6 Fetching origin/main...")
    must("git fetch -q origin main", "git fetch failed")
    target = must("git rev-parse origin/main", "Cannot read origin/main").strip()
    changed = target != previous
    if changed:
        rc, _ = run("git merge-base --is-ancestor HEAD origin/main")
        if rc != 0:
            raise DeployError(f"origin/main ({target[:7]}) is not a fast-forward of the Pi's "
                              f"{previous[:7]}. Nothing changed.", REFUSED)
        log(f"    {previous[:7]} -> {target[:7]}")
    else:
        log(f"    Already at {target[:7]}." + (" Rebuilding anyway." if rebuild else ""))

    # 3. Safety net
    snapshot = None
    if backup and (changed or rebuild):
        log("3/6 Snapshot of the database before deploying...")
        out = must("python3 -B scripts/db_backup.py backup", "Pre-deploy snapshot failed; nothing deployed")
        snapshot = next((w for w in out.split() if w.startswith("german_") and w.endswith(".db")), None)
        log(f"    {snapshot or 'snapshot taken'}")
    else:
        log("3/6 Snapshot skipped" + (" (--no-backup)." if not backup else " (nothing to deploy)."))
    help_text = None
    if changed or rebuild:
        # Keep the running image so a bad deploy can be undone without a rebuild.
        run("; ".join(f"docker image inspect {i}:latest >/dev/null 2>&1 && "
                      f"docker tag {i}:latest {i}:rollback" for i in IMAGES) + "; true")
        help_text = rollback_help(host, repo, previous, snapshot)

    short = target[:7]
    if changed or rebuild:
        # 4. Pull + build while the old container keeps serving
        log("4/6 Pulling and building (the running container keeps serving)...")
        if changed:
            must("git merge -q --ff-only origin/main", "git pull --ff-only failed; nothing deployed")
        rc, out = run(f"GIT_COMMIT={short} docker compose build --quiet")
        if rc != 0:
            if changed:
                run(f"git reset -q --hard {previous}")
            raise DeployError(f"Build failed (exit {rc}). The checkout is back at {previous[:7]} and "
                              f"the previous container is still running.\n{_tail(out)}", BUILD_FAILED)
        # 5. Recreate
        log("5/6 Recreating the stack...")
        rc, out = run(f"GIT_COMMIT={short} docker compose up -d --no-build")
        if rc != 0:
            raise DeployError(f"docker compose up failed (exit {rc}).\n{_tail(out)}", SMOKE_FAILED, help_text)
    else:
        log("4/6 Build skipped (nothing new).")
        log("5/6 Recreate skipped.")

    # 6. Smoke checks
    log("6/6 Smoke checks on the Pi...")
    problems = smoke(run, port, short, health_wait, sleep, admin_port)
    if problems:
        msg = "Smoke check failed:\n" + "\n".join(f"    - {p}" for p in problems)
        if help_text is None:
            msg += (f"\nNothing was deployed: the running stack does not match {short}. "
                    "Check `docker compose ps` on the Pi, or run again with --rebuild.")
        raise DeployError(msg, SMOKE_FAILED, help_text)
    subject = must("git log -1 --format=%s", "Cannot read the commit subject", SMOKE_FAILED).strip()
    run(f"echo \"$(date -Iseconds) {previous[:7]} -> {short} ok\" >> {DEPLOY_LOG}")
    return Result(commit=short, subject=subject, previous=previous[:7], changed=changed)


def smoke(run: Runner, port: int, short: str, wait: int,
          sleep: Callable[[float], None], admin_port: int = DEFAULT_ADMIN_PORT) -> list[str]:
    """Problems found, or ``[]``.  Waits up to *wait* seconds for healthy
    containers and an API reporting commit *short*."""
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + wait
    health, states = None, {}
    while True:
        rc, out = run(f"curl -s -m 5 {base}/health; echo; "
                      f"docker inspect -f '{{{{.Name}}}} {{{{.State.Health.Status}}}}' "
                      f"{' '.join(CONTAINERS)}")
        lines = out.splitlines()
        try:
            health = json.loads(lines[0]) if lines else None
        except ValueError:
            health = None
        states = {}
        for line in lines[1:]:
            name, _, state = line.strip().lstrip("/").partition(" ")
            if name in CONTAINERS:
                states[name] = state
        all_healthy = all(states.get(c) == "healthy" for c in CONTAINERS)
        if health and health.get("commit") == short and all_healthy:
            break
        if time.monotonic() >= deadline:
            break
        sleep(3)

    problems = []
    if not health or health.get("status") != "ok":
        problems.append("/health did not answer ok")
    elif health.get("commit") != short:
        problems.append(f"/health reports commit {health.get('commit')}, expected {short}")
    for c in CONTAINERS:
        if states.get(c) != "healthy":
            problems.append(f"{c} health is '{states.get(c) or 'unknown'}', expected 'healthy'")
    rc, out = run(f"curl -s -m 10 -o /dev/null -w '%{{http_code}} ' {base}/app/; "
                  f"curl -s -m 10 -o /dev/null -w '%{{http_code}} ' {base}/queue; "
                  f"curl -s -m 10 -o /dev/null -w '%{{http_code}}' "
                  f"http://127.0.0.1:{admin_port}/_stcore/health")
    codes = out.split() + ["nothing"] * 3
    for label, code in zip(("/app/", "/queue", "Streamlit /_stcore/health"), codes):
        if code != "200":
            problems.append(f"{label} answered {code}")
    return problems


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Update the Pi to the latest main (issue #70).")
    p.add_argument("--host", default=DEFAULT_HOST, help=f"SSH host (default {DEFAULT_HOST})")
    p.add_argument("--repo", default=DEFAULT_REPO, help=f"checkout on the Pi (default {DEFAULT_REPO})")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="API port on the Pi")
    p.add_argument("--admin-port", type=int, default=DEFAULT_ADMIN_PORT, help="Streamlit port on the Pi")
    p.add_argument("--no-backup", action="store_true", help="skip the pre-deploy snapshot")
    p.add_argument("--rebuild", action="store_true", help="rebuild and recreate even if already up to date")
    p.add_argument("--health-wait", type=int, default=90, help="seconds to wait for a healthy container")
    a = p.parse_args(argv)
    try:
        r = deploy(ssh_runner(a.host, a.repo), host=a.host, repo=a.repo, port=a.port,
                   admin_port=a.admin_port,
                   backup=not a.no_backup, rebuild=a.rebuild,
                   health_wait=a.health_wait)
    except DeployError as e:
        print(f"\nDEPLOY STOPPED: {e}", file=sys.stderr)
        if e.rollback:
            print("\n" + e.rollback, file=sys.stderr)
        return e.code
    print(f"\nLive on {a.host}: {r.commit} {r.subject}"
          + ("" if r.changed else " (same commit, rebuilt)" if a.rebuild else " (already up to date)"))
    return OK


if __name__ == "__main__":
    sys.exit(main())
