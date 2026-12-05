"""Tests for the one-command Pi update (issue #70) against a scripted fake Pi."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import deploy_pi  # noqa: E402

OLD = "a" * 40
NEW = "b" * 40


class FakePi:
    """Answers the commands deploy_pi sends; records them in order."""

    def __init__(self, *, branch="main", dirty="", head=OLD, remote=NEW, ff=True,
                 build_ok=True, up_ok=True, live_commit=None, health="healthy",
                 admin_health="healthy", app="200", queue="200", admin="200",
                 backup_ok=True, unreachable=False):
        self.__dict__.update(locals())
        self.cmds: list[str] = []

    def __call__(self, cmd: str):
        self.cmds.append(cmd)
        if self.unreachable:
            return 255, "ssh: connect to host pi5a: Connection timed out"
        if cmd.startswith("git rev-parse --abbrev-ref HEAD"):
            return 0, "\n".join([self.branch, *([self.dirty] if self.dirty else [])])
        if cmd == "git rev-parse HEAD":
            return 0, self.head
        if cmd.startswith("git fetch"):
            return 0, ""
        if cmd == "git rev-parse origin/main":
            return 0, self.remote
        if cmd.startswith("git merge-base --is-ancestor"):
            return (0 if self.ff else 1), ""
        if cmd.startswith("python3 -B scripts/db_backup.py backup"):
            if not self.backup_ok:
                return 1, "FAILED: Database not found"
            return 0, "Snapshot german_2026-11-29_190000.db (368.0 KB) passed the integrity check."
        if cmd.startswith("docker image inspect"):
            return 0, ""
        if cmd.startswith("git merge -q --ff-only"):
            self.head = self.remote
            return 0, ""
        if "docker compose build" in cmd:
            return (0, "") if self.build_ok else (1, "ERROR: failed to solve: pip install")
        if "docker compose up" in cmd:
            return (0, "") if self.up_ok else (1, "error")
        if cmd.startswith("git reset -q --hard"):
            self.head = cmd.split()[-1]
            return 0, ""
        if cmd.startswith("curl -s -m 5"):
            commit = self.live_commit if self.live_commit is not None else self.head[:7]
            return 0, json.dumps({"status": "ok", "db": "/data/german.db", "schema_version": 2,
                                  "commit": commit}) + \
                f"\n/german-practice-api-1 {self.health}\n/german-practice-admin-1 {self.admin_health}"
        if cmd.startswith("curl -s -m 10"):
            return 0, f"{self.app} {self.queue} {self.admin}"
        if cmd.startswith("git log -1"):
            return 0, "Merge pull request #99 from x/y"
        if cmd.startswith("echo "):
            return 0, ""
        raise AssertionError(f"unexpected command: {cmd}")


def _deploy(pi, **kw):
    return deploy_pi.deploy(pi, log=lambda _m: None, health_wait=0, sleep=lambda _s: None, **kw)


def _index(pi, prefix):
    return next(i for i, c in enumerate(pi.cmds) if prefix in c)


def test_deploys_the_latest_main_and_reports_the_live_commit():
    pi = FakePi()
    r = _deploy(pi)
    assert (r.commit, r.previous, r.changed) == (NEW[:7], OLD[:7], True)
    assert r.subject.startswith("Merge pull request")
    # Order: checks, snapshot and rollback tag before pulling; build before recreate.
    order = [_index(pi, s) for s in ("git status --porcelain", "merge-base --is-ancestor",
                                     "db_backup.py backup", "docker tag", "--ff-only origin/main",
                                     "docker compose build", "docker compose up -d --no-build",
                                     "curl -s -m 5")]
    assert order == sorted(order)
    assert f"GIT_COMMIT={NEW[:7]} docker compose build" in pi.cmds[_index(pi, "compose build")]
    assert any("deploy.log" in c for c in pi.cmds)


def test_refuses_local_changes_on_the_pi_without_touching_anything():
    pi = FakePi(dirty=" M german_pipeline/api.py")
    with pytest.raises(deploy_pi.DeployError) as e:
        _deploy(pi)
    assert e.value.code == deploy_pi.REFUSED and "local changes" in str(e.value)
    assert "german_pipeline/api.py" in str(e.value)
    assert not any(c.startswith(("git fetch", "git merge", "docker", "python3")) for c in pi.cmds)


def test_refuses_another_branch():
    with pytest.raises(deploy_pi.DeployError, match="not main"):
        _deploy(FakePi(branch="feature/x"))


def test_refuses_a_pull_that_is_not_a_fast_forward():
    pi = FakePi(ff=False)
    with pytest.raises(deploy_pi.DeployError) as e:
        _deploy(pi)
    assert e.value.code == deploy_pi.REFUSED and "fast-forward" in str(e.value)
    assert not any(c.startswith(("git merge -q", "docker compose", "python3")) for c in pi.cmds)


def test_no_deploy_without_the_pre_deploy_snapshot():
    pi = FakePi(backup_ok=False)
    with pytest.raises(deploy_pi.DeployError, match="snapshot failed"):
        _deploy(pi)
    assert not any("--ff-only origin/main" in c or "docker compose" in c for c in pi.cmds)


def test_a_failed_build_keeps_the_old_container_and_resets_the_checkout():
    pi = FakePi(build_ok=False)
    with pytest.raises(deploy_pi.DeployError) as e:
        _deploy(pi)
    assert e.value.code == deploy_pi.BUILD_FAILED
    assert "previous container is still running" in str(e.value) and "pip install" in str(e.value)
    assert f"git reset -q --hard {OLD}" in pi.cmds
    assert not any("docker compose up" in c for c in pi.cmds)
    assert pi.head == OLD


@pytest.mark.parametrize("kw, expect", [
    ({"live_commit": "0000000"}, "reports commit 0000000"),
    ({"health": "unhealthy"}, "german-practice-api-1 health is 'unhealthy'"),
    ({"admin_health": "starting"}, "german-practice-admin-1 health is 'starting'"),
    ({"admin": "502"}, "Streamlit /_stcore/health answered 502"),
    ({"app": "404"}, "/app/ answered 404"),
    ({"queue": "500"}, "/queue answered 500"),
])
def test_a_failing_smoke_check_exits_non_zero_with_rollback_steps(kw, expect):
    pi = FakePi(**kw)
    with pytest.raises(deploy_pi.DeployError) as e:
        _deploy(pi)
    assert e.value.code == deploy_pi.SMOKE_FAILED and expect in str(e.value)
    assert f"git reset -q --hard {OLD[:7]}" in e.value.rollback
    assert "german-practice-api:rollback german-practice-api:latest" in e.value.rollback
    assert "german-practice-admin:rollback german-practice-admin:latest" in e.value.rollback
    assert "german_2026-11-29_190000.db" in e.value.rollback


def test_already_up_to_date_only_checks():
    pi = FakePi(remote=OLD)
    r = _deploy(pi)
    assert r.changed is False and r.commit == OLD[:7]
    assert not any(c.startswith(("git merge", "python3")) or "docker compose" in c for c in pi.cmds)


def test_up_to_date_but_stale_container_suggests_rebuild_not_rollback():
    pi = FakePi(remote=OLD, live_commit="1234567")
    with pytest.raises(deploy_pi.DeployError) as e:
        _deploy(pi)
    assert e.value.code == deploy_pi.SMOKE_FAILED and e.value.rollback is None
    assert "--rebuild" in str(e.value)
    assert not any("docker tag" in c for c in pi.cmds)


def test_rebuild_when_up_to_date():
    pi = FakePi(remote=OLD)
    _deploy(pi, rebuild=True)
    assert any("docker compose build" in c for c in pi.cmds)
    assert not any(c.startswith("git merge -q") for c in pi.cmds)


def test_unreachable_pi():
    with pytest.raises(deploy_pi.DeployError) as e:
        _deploy(FakePi(unreachable=True))
    assert e.value.code == deploy_pi.UNREACHABLE


def test_main_prints_the_live_commit_and_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(deploy_pi, "ssh_runner", lambda host, repo: FakePi())
    assert deploy_pi.main(["--health-wait", "0"]) == 0
    assert f"Live on pi5a: {NEW[:7]} Merge pull request" in capsys.readouterr().out
    monkeypatch.setattr(deploy_pi, "ssh_runner", lambda host, repo: FakePi(queue="500"))
    assert deploy_pi.main(["--health-wait", "0"]) == deploy_pi.SMOKE_FAILED
    err = capsys.readouterr().err
    assert "DEPLOY STOPPED" in err and "To roll back" in err


def test_output_is_ascii_for_the_windows_console():
    (ROOT / "scripts" / "deploy_pi.py").read_text(encoding="utf-8").encode("ascii")


TAILSCALE_BANNER = ("# Tailscale SSH requires an additional check.\n"
                    "# To authenticate, visit: https://login.tailscale.com/a/xyz\n"
                    "# Authentication checked with Tailscale SSH.\n")


def _fake_ssh(monkeypatch, rc, stdout, stderr):
    import subprocess
    seen = {}

    def fake_run(args, **kw):
        seen["args"] = args
        return subprocess.CompletedProcess(args, rc, stdout, stderr)

    monkeypatch.setattr(deploy_pi.subprocess, "run", fake_run)
    return seen


def test_ssh_banner_on_stderr_is_not_read_as_local_changes(monkeypatch):
    # Tailscale SSH prints its login check on stderr, then runs the command.
    _fake_ssh(monkeypatch, 0, "main\n", TAILSCALE_BANNER)
    run = deploy_pi.ssh_runner("pi5a", "~/language_learning")
    assert run("git rev-parse --abbrev-ref HEAD && git status --porcelain") == (0, "main")


def test_ssh_errors_keep_stderr_for_the_message(monkeypatch):
    seen = _fake_ssh(monkeypatch, 1, "partial\n", "fatal: not a git repository\n")
    rc, out = deploy_pi.ssh_runner("pi5a", "~/language_learning")("git status")
    assert rc == 1 and "partial" in out and "fatal: not a git repository" in out
    assert seen["args"][-1] == "cd ~/language_learning && git status"
