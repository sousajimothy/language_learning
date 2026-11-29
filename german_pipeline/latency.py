"""
Response latency as a fluency signal (issue #15).

A correct answer given in 1 second is not the same as one that took 10: the
second is fragile recall. Shared by the CLI ``practice`` command and the
Streamlit Practice page so both use the same tiers.
"""

from __future__ import annotations

from typing import Iterable, Optional

FAST_MS = 3_000   # below: automatic recall
SLOW_MS = 8_000   # at or above: laboured recall
MIN_FOR_AVERAGE = 3  # fewer correct answers than this: no session average

# (emoji, label) per tier
TIERS = {
    "fast": ("⚡", "Fast"),
    "okay": ("🕐", "Okay"),
    "slow": ("🐢", "Slow"),
}


def tier(latency_ms: Optional[float]) -> Optional[str]:
    """'fast' | 'okay' | 'slow', or None when the latency is unknown (None or <= 0)."""
    if not latency_ms or latency_ms <= 0:
        return None
    if latency_ms < FAST_MS:
        return "fast"
    if latency_ms < SLOW_MS:
        return "okay"
    return "slow"


def seconds(latency_ms: float) -> str:
    return f"{latency_ms / 1000:.1f}s"


def badge(latency_ms: Optional[float]) -> str:
    """'⚡ 1.2s' style badge for a correct answer; '' when the latency is unknown."""
    t = tier(latency_ms)
    return f"{TIERS[t][0]} {seconds(latency_ms)}" if t else ""


def session_average_ms(latencies: Iterable[Optional[float]]) -> Optional[float]:
    """Mean of the known latencies, or None with fewer than MIN_FOR_AVERAGE of them."""
    known = [ms for ms in latencies if ms and ms > 0]
    if len(known) < MIN_FOR_AVERAGE:
        return None
    return sum(known) / len(known)
