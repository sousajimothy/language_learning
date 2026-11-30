"""Guards for the Docker deployment files (issue #68).  No Docker needed."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _compose() -> str:
    return (ROOT / "compose.yaml").read_text(encoding="utf-8")


def test_every_published_port_is_bound_to_localhost():
    ports = re.findall(r'^\s*-\s*"([^"]*:\d+)"\s*$', _compose(), flags=re.M)
    published = [p for p in ports if re.search(r":\d+$", p) and not p.startswith("/")]
    assert published, "compose.yaml publishes no port"
    for p in published:
        assert p.startswith("127.0.0.1:"), f"port not localhost-only: {p}"


def test_compose_never_uses_funnel_or_host_network():
    text = _compose().lower()
    assert "network_mode: host" not in text
    assert "funnel" not in text.replace("never funnel", "")


def test_build_context_is_an_allow_list_without_secrets_or_data():
    lines = [l.strip() for l in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")]
    assert lines[0] == "*", "the build context must start from nothing"
    allowed = {l[1:].rstrip("/") for l in lines if l.startswith("!")}
    assert not allowed & {".env", "output", "data", ".streamlit/secrets.toml"}
    assert {"german_pipeline", "phone_app", "requirements-api.txt"} <= allowed


def test_image_installs_pinned_requirements_only():
    reqs = [l.split("#")[0].strip() for l in (ROOT / "requirements-api.txt").read_text().splitlines()]
    reqs = [r for r in reqs if r]
    assert reqs and all("==" in r for r in reqs), "pin every requirement for repeatable builds"
    names = {r.split("==")[0].lower() for r in reqs}
    assert "streamlit" not in names and "pandas" not in names
    # The Reader's word lookups (issue #44) call OpenAI from the API.
    assert {"openai", "python-dotenv"} <= names


def test_data_folder_is_gitignored():
    assert re.search(r"^data/$", (ROOT / ".gitignore").read_text(encoding="utf-8"), flags=re.M)


def test_backup_units_run_as_the_pi_user_and_write_only_snapshots():
    units = sorted((ROOT / "deploy" / "pi").glob("german-practice-backup*.service"))
    assert [u.name for u in units] == ["german-practice-backup-pull.service",
                                       "german-practice-backup.service"]
    for unit in units:
        text = unit.read_text(encoding="utf-8")
        assert "User=jae" in text and "User=root" not in text
        assert "ProtectSystem=strict" in text and "ProtectHome=read-only" in text
        assert re.findall(r"^ReadWritePaths=(.*)$", text, flags=re.M) == \
            ["/home/jae/language_learning-backups"]
        assert "192.168." not in text, "LAN addresses belong in pull.env, not the repo"


def test_backup_timers_persist_across_reboots():
    for name in ("german-practice-backup.timer", "german-practice-backup-pull.timer"):
        text = (ROOT / "deploy" / "pi" / name).read_text(encoding="utf-8")
        assert "Persistent=true" in text and "WantedBy=timers.target" in text


def test_admin_image_is_pinned_and_never_copies_secrets():
    reqs = [l.split("#")[0].strip() for l in (ROOT / "requirements-admin.txt").read_text().splitlines()]
    reqs = [r for r in reqs if r]
    assert reqs and all("==" in r for r in reqs)
    docker = (ROOT / "Dockerfile.admin").read_text(encoding="utf-8")
    copies = re.findall(r"^COPY (.+)$", docker, flags=re.M)
    assert copies and not any(".env" in c or "output" in c or "data/" in c for c in copies)
    assert "USER 1000:1000" in docker and "HEALTHCHECK" in docker


def test_the_key_reaches_the_containers_only_at_run_time():
    """The admin app and, for the Reader's word lookups (issue #44), the API
    read the key from the optional .env at run time; it is never in compose
    or in an image."""
    text = _compose()
    api, admin = text.split("\n  admin:\n")
    for service in (api, admin):
        assert re.search(r"env_file:\s*\n\s*- path: \.env\s*\n\s*required: false", service)
    assert "OPENAI" not in text
    for name in ("Dockerfile", "Dockerfile.admin"):
        docker = (ROOT / name).read_text(encoding="utf-8")
        assert not any(".env" in c for c in re.findall(r"^COPY (.+)$", docker, flags=re.M))


def test_api_image_carries_the_word_trees_app():
    """The phone app serves the Wortbäume app at /app/trees/ (issue #36)."""
    allowed = {l.strip()[1:].rstrip("/") for l in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
               if l.strip().startswith("!")}
    files = {"word_trees/index.html", "word_trees/app.js", "word_trees/styles.css",
             "word_trees/data.js", "word_trees/audio"}
    assert files <= allowed
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY word_trees/index.html word_trees/app.js word_trees/styles.css word_trees/data.js word_trees/" in docker
    assert "COPY word_trees/audio/ word_trees/audio/" in docker
    for f in ("index.html", "app.js", "styles.css", "data.js", "audio/manifest.js"):
        assert (ROOT / "word_trees" / f).is_file(), f
