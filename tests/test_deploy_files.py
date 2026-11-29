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
    assert "openai" not in names and "streamlit" not in names


def test_data_folder_is_gitignored():
    assert re.search(r"^data/$", (ROOT / ".gitignore").read_text(encoding="utf-8"), flags=re.M)
