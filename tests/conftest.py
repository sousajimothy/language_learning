"""Shared test settings."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_clip_check(monkeypatch):
    """Tests never transcribe clips through OpenAI (issue #133): the check is
    off unless a test turns it on and supplies a fake."""
    monkeypatch.setenv("GERMAN_PIPELINE_CHECK_CLIPS", "0")
