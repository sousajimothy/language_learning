"""
cli.py — Command-line entrypoint for the German practice pipeline.

Usage:
    python cli.py --help
    python cli.py init [--db PATH]
    python cli.py import-table --path FILE --source LABEL [--format {pipeline,anki}] [--db PATH]
      FILE may be .tsv / .csv / .xlsx (pipeline mode) or .tsv/.csv (anki mode)
      Stored source label is automatically prefixed: pipeline:<LABEL> or anki:<LABEL>
    python cli.py import-word-trees [--db PATH] [--dry-run] [--no-backup]
      Word-tree verbs (word_trees/data.js) as practice items under source 'word_trees'
    python cli.py practice    [--db PATH] [--n N] [--source LABEL] [--source-prefix PREFIX]
                              [--seed INT] [--mode MODE] [--extra]
      Today's plan by default (same items and order as GET /queue);
      --extra for optional practice beyond it
    python cli.py stats      [--db PATH] [--days N] [--source LABEL] [--source-prefix PREFIX]
    python cli.py report     [--db PATH] [--days N] [--n N] [--source LABEL] [--source-prefix PREFIX]
    python cli.py export-pack       [--db PATH] [--days N] [--worst-n N] [--missed-n N]
                                   [--min-attempts N] [--source LABEL] [--source-prefix PREFIX]
                                   [--alltime-scope {filtered,global}] [--out-dir DIR]
    python cli.py generate-examples [--db PATH] [--max-per-item N] [--limit N]
                                   [--source LABEL] [--source-prefix PREFIX] [--dry-run]
    python cli.py enrich-vocab      [--db PATH] [--dry-run | --preview N] [--limit N]
                                   [--batch-size N] [--price-in USD] [--price-out USD] [--no-backup]

Source-label convention
-----------------------
``import-table`` prepends the format name as a namespace prefix before
storing in the DB, unless the label already begins with a known prefix:

    --format pipeline --source teams_01   →  stored as ``pipeline:teams_01``
    --format anki     --source deck_A     →  stored as ``anki:deck_A``

``practice`` runs today's plan (``german_pipeline.daily``) over all sources;
``--source`` / ``--source-prefix`` narrow the plan, as ``GET /queue`` does.
``practice --extra`` (and ``quick``, ``drill-*``, ``focus``) default to the
latest pipeline source so that structured (richer) items are practised.  Use
``--source-prefix`` to change this, e.g. ``--source-prefix anki:`` or
``--source-prefix ""`` for everything.
"""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

import typer

from german_pipeline import daily as daily_plan   # `daily` is also a CLI command
from german_pipeline import drills
from german_pipeline import grade as grade_module
from german_pipeline import ingest_export
from german_pipeline import storage
from german_pipeline import streak as streak_mod
from german_pipeline import xp as xp_mod
from german_pipeline import goals as goals_mod
from german_pipeline import srs as srs_mod
from german_pipeline import sessions as sessions_mod
from german_pipeline import contrast as contrast_mod
from german_pipeline import explainers as explainers_mod
from german_pipeline import languages as languages_mod
from german_pipeline import sep_verbs as sep_verbs_mod

app = typer.Typer(
    name="german-pipeline",
    help="German vocabulary practice pipeline CLI.",
    add_completion=False,
    no_args_is_help=True,
)

#: $GERMAN_PIPELINE_DB (set in the Pi's containers, issue #72) or output/german.db.
_DEFAULT_DB = Path(os.environ.get("GERMAN_PIPELINE_DB") or "output/german.db")

# Glob patterns for file discovery
_FULL_VOCAB_GLOB          = "*_full_vocab_export.xlsx"   # used by import-latest
_DEFAULT_PIPELINE_PATTERN = "*_full_vocab_export.xlsx"
_DEFAULT_ANKI_PATTERN     = "*_anki_vocab_export.tsv"

# Source-label prefixes used to namespace imports by format
_KNOWN_PREFIXES: tuple[str, ...] = ("pipeline:", "anki:")


def _hash_file(path: Path) -> Optional[str]:
    """Return the SHA-256 hex digest of *path*'s contents, or ``None`` on error.

    Reads the file in 64 KiB chunks to avoid loading large files into memory.
    Returns ``None`` if the file cannot be read (permissions, race conditions,
    etc.) so callers can gracefully fall back to the path/mtime dedup key.
    """
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


class ImportFormat(str, Enum):
    """Explicit format selector for ``import-table``."""
    pipeline = "pipeline"
    anki     = "anki"


class PracticeMode(str, Enum):
    """Drill-type focus mode for ``practice`` sessions."""
    mixed    = "mixed"
    translate = "translate"
    articles  = "articles"
    cloze     = "cloze"
    mcq      = "mcq"


class AllTimeScope(str, Enum):
    """Controls whether the most-missed all-time query in ``export-pack``
    applies the same source filter as the worst-items query, or spans all
    sources globally.
    """
    filtered     = "filtered"   # same source/source-prefix filter as worst-items
    global_      = "global"     # no source filter — truly all-time, all sources


class DeriveSource(str, Enum):
    """Strategy for deriving a source label from a file path in ``import-dir``."""
    stem     = "stem"      # file stem (basename without extension)
    relative = "relative"  # relative path from --dir, separators replaced by "__"


#: Maps each :data:`PracticeMode` to the ``allowed_types`` set forwarded to
#: :func:`drills.pick_drill_with_pool`.  ``None`` means no restriction.
_MODE_ALLOWED_TYPES: dict[PracticeMode, set[str] | None] = {
    PracticeMode.mixed:    None,
    PracticeMode.translate: {"en_to_de"},
    PracticeMode.articles:  {"article", "mcq_article"},
    PracticeMode.cloze:     {"cloze", "sep_verb", "grammar_form", "contrast"},
    PracticeMode.mcq:       {"mcq_en_to_de", "mcq_article", "grammar_choice"},
}


def _prefixed_source(source: str, fmt: ImportFormat) -> str:
    """Return *source* with a ``'<fmt>:'`` namespace prefix.

    If *source* already starts with a known prefix it is returned unchanged
    to prevent double-prefixing (e.g. re-importing the same file).
    """
    if any(source.startswith(p) for p in _KNOWN_PREFIXES):
        return source
    return f"{fmt.value}:{source}"


# ---------------------------------------------------------------------------
# --since parsing helper
_SINCE_RELATIVE_RE = re.compile(r"^(\d+)([dh])$")

_SINCE_HELP_EXAMPLES = (
    "Accepted formats:\n"
    "  Relative : 7d, 48h\n"
    "  Date     : 2026-02-20\n"
    "  Datetime : 2026-02-20T14:30  or  2026-02-20T14:30:00"
)


def _parse_since(since: str, tz: str) -> float:
    """Parse a ``--since`` value into a Unix-epoch cutoff (seconds, float).

    *tz* is ``"local"`` or ``"utc"`` and controls how bare dates/datetimes
    are interpreted.  Relative offsets (``"7d"``, ``"48h"``) are always
    relative to the current UTC instant.

    Raises :class:`ValueError` with a human-readable message when the value
    cannot be parsed.
    """
    s = since.strip()

    # ── Relative: Nd or Nh ────────────────────────────────────────────────
    m = _SINCE_RELATIVE_RE.match(s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = timedelta(days=n) if unit == "d" else timedelta(hours=n)
        return (datetime.now(timezone.utc) - delta).timestamp()

    # ── Absolute: date or datetime ────────────────────────────────────────
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    else:
        raise ValueError(
            f"Cannot parse --since value: {since!r}\n   {_SINCE_HELP_EXAMPLES}"
        )

    # Attach timezone: naive datetime.timestamp() uses local time (Python 3
    # guarantee), which is exactly what we want for --since-tz local.
    if tz == "utc":
        dt = dt.replace(tzinfo=timezone.utc)
    # For local, leave dt naive — timestamp() will treat it as local time.
    return dt.timestamp()


# Bulk-import helpers  (used by import-dir; import-table/import-latest kept as-is)
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class _ImportResult:
    """Return value from :func:`_import_one_file`."""
    already_imported: bool = False
    rows_read:        int  = 0
    inserted:         int  = 0
    updated:          int  = 0
    skipped_rows:     int  = 0   # row-level duplicates within the file


def _import_exists(
    con: "sqlite3.Connection",
    source: str,
    file_hash: Optional[str],
    file_path: str,
    file_mtime: float,
) -> bool:
    """Return ``True`` if this file is already recorded in the imports ledger.

    Uses ``(source, file_hash)`` as the primary dedup key when the hash is
    available, falling back to ``(source, file_path, file_mtime)`` otherwise.
    """
    if file_hash is not None:
        return con.execute(
            "SELECT 1 FROM imports WHERE source = ? AND file_hash = ? LIMIT 1",
            (source, file_hash),
        ).fetchone() is not None
    return con.execute(
        "SELECT 1 FROM imports"
        " WHERE source = ? AND file_path = ? AND file_mtime = ? LIMIT 1",
        (source, file_path, file_mtime),
    ).fetchone() is not None


def _derive_label(path: Path, base_dir: Path, strategy: DeriveSource) -> str:
    """Return the raw (unprefixed) source label for *path*.

    * ``stem``     — file stem (basename without extension).
    * ``relative`` — path relative to *base_dir* with OS separators replaced
                     by ``"__"``, extension included (ensures uniqueness in
                     recursive scans).
    """
    if strategy == DeriveSource.stem:
        return path.stem
    rel = path.relative_to(base_dir)
    return str(rel).replace("\\", "__").replace("/", "__")


def _import_one_file(
    con: "sqlite3.Connection",
    path: Path,
    fmt: ImportFormat,
    stored_source: str,
) -> _ImportResult:
    """Import a single file, checking the ledger for duplicates first.

    Returns an :class:`_ImportResult`.  Raises :class:`ValueError` if the
    file cannot be parsed (caller decides whether to abort or continue).
    """
    file_hash  = _hash_file(path)
    file_mtime = path.stat().st_mtime

    # Check ledger before touching the file contents.
    if _import_exists(con, stored_source, file_hash, str(path.resolve()), file_mtime):
        return _ImportResult(already_imported=True)

    # Parse (raises ValueError on bad format/missing headers/etc.)
    rows = ingest_export.read_table(path, fmt=fmt.value)
    if not rows:
        return _ImportResult(already_imported=False, rows_read=0)

    inserted, updated = ingest_export.upsert_vocab_items(con, rows, stored_source)
    storage.record_import(
        con,
        ts=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        file_path=str(path.resolve()),
        file_mtime=file_mtime,
        file_hash=file_hash,
        format=fmt.value,
        source=stored_source,
        rows_read=len(rows),
        inserted=inserted,
        updated=updated,
        skipped=len(rows) - inserted - updated,
    )
    return _ImportResult(
        already_imported=False,
        rows_read=len(rows),
        inserted=inserted,
        updated=updated,
        skipped_rows=len(rows) - inserted - updated,
    )


# ---------------------------------------------------------------------------
# Shared CLI helpers
# ---------------------------------------------------------------------------

def _validate_source_opts(
    source: Optional[str], source_prefix: Optional[str]
) -> None:
    """Exit with an error if both source filter options are given."""
    if source and source_prefix:
        typer.echo(
            "❌ --source and --source-prefix are mutually exclusive.", err=True
        )
        raise typer.Exit(code=1)


def _cutoff_iso(days: int) -> str:
    """Return an ISO-8601 UTC cutoff timestamp *days* ago.

    Uses the same ``'T'`` separator and ``'+00:00'`` suffix as the ``ts``
    values stored by the practice command, ensuring string comparisons in
    SQLite are byte-accurate.
    """
    return (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).replace(microsecond=0).isoformat()


def _trunc(s: Optional[str], width: int) -> str:
    """Truncate *s* to *width* characters, appending '…' if cut."""
    s = s or ""
    return s if len(s) <= width else s[: width - 1] + "…"


def _fmt_ts(ts: Optional[str]) -> str:
    """Format an ISO timestamp as 'YYYY-MM-DD', or '—' if ``None``."""
    return ts[:10] if ts else "—"


def _latency_badge(latency_ms: Optional[int]) -> str:
    """Return a latency badge like '⚡ 1.2s' for a correct answer.

    Tiers (german_pipeline.latency): < 3000 ms ⚡, 3000-7999 ms 🕐, >= 8000 ms 🐢.
    Returns '' when latency is unknown (None or <= 0).
    """
    from german_pipeline import latency

    return latency.badge(latency_ms)


def _avg_response_line(latencies: list[int]) -> str:
    """Session-summary line for mean latency of correct answers.

    Returns '' when fewer than 3 correct answers have a known latency.
    """
    from german_pipeline import latency

    avg = latency.session_average_ms(latencies)
    if avg is None:
        return ""
    return f"   Avg response   : {latency.seconds(avg)}  (correct answers only)\n"


def _fmt_rate(rate: float) -> str:
    """Format a 0.0–1.0 rate as a whole-percent string: '68%'."""
    return f"{rate * 100:.0f}%"


def _streak_value(st: "streak_mod.Streak") -> str:
    """'7 days (longest 14)' for the stats block and the session summary."""
    value = f"{st.current} day{'s' if st.current != 1 else ''}"
    if st.alive_from_yesterday:
        value += " (practise today to add one)"
    elif st.longest > st.current:
        value += f" (longest {st.longest})"
    return value


def _fmt_xp(n: int) -> str:
    """1840 -> '1 840' (grouped like the examples in issue #12)."""
    return f"{n:,}".replace(",", " ")


def _has_xp(con) -> bool:
    """``attempts.xp`` exists (``stats``/``report`` don't migrate the DB)."""
    return any(r[1] == "xp" for r in con.execute("PRAGMA table_info(attempts)"))


def _xp_progress(con) -> "Optional[xp_mod.Progress]":
    return xp_mod.Progress(total=xp_mod.total_xp(con)) if _has_xp(con) else None


def _print_stats_block(
    s: dict, days: int, header: str = "📊 Practice stats",
    day_streak: "Optional[streak_mod.Streak]" = None,
    progress: "Optional[xp_mod.Progress]" = None,
    last_session: "Optional[sessions_mod.Delta]" = None,
) -> None:
    """Render the summary metrics block shared by stats and report."""
    att = s["attempts_count"]
    nm  = s["near_miss_count"]
    nm_note = (
        f"({_fmt_rate(s['near_miss_rate'])} of attempts)" if att else "(—)"
    )
    avg_lat = s.get("avg_latency_ms")
    avg_lat_str = (
        f"{avg_lat / 1000:.1f}s  (correct answers)" if avg_lat is not None else "—"
    )
    typer.echo(
        f"\n{header}  [last {days} days]\n"
        f"   Source filter  : {s['filter_label']}\n"
        f"   {'─' * 38}\n"
        f"   Vocab items    : {s['vocab_count']}\n"
        f"   Attempts       : {att}\n"
        f"   Accuracy       : {_fmt_rate(s['accuracy'])}\n"
        f"   Near misses    : {nm}  {nm_note}\n"
        f"   Avg latency    : {avg_lat_str}\n"
        f"   Last attempt   : {_fmt_ts(s['last_seen'])}\n"
        + (f"   Day streak     : {_streak_value(day_streak)}\n" if day_streak else "")
        + (f"   Total XP       : {_fmt_xp(progress.total)}  (Level {progress.level}, "
           f"{_fmt_xp(progress.to_next)} to Level {progress.level + 1})\n"
           if progress else "")
        + (f"   Streak freezes : {_freeze_text(day_streak)}\n" if day_streak else "")
        + (f"   Last session   : {_last_session_value(last_session)}\n" if last_session else "")
    )


def _last_session(con, source, source_prefix, pipeline_only,
                  language: str = "de") -> "Optional[sessions_mod.Delta]":
    """Last session vs. the one before, within the stats source filter (#17).

    Needs ``attempts.session_id`` (``stats``/``report`` don't migrate the DB).
    """
    if not any(r[1] == "session_id" for r in con.execute("PRAGMA table_info(attempts)")):
        return None
    if source is None and source_prefix is None and pipeline_only:
        source_prefix = "pipeline:"
    return sessions_mod.last_session_delta(con, source=source, source_prefix=source_prefix,
                                           language=language)


def _last_session_value(d: "sessions_mod.Delta") -> str:
    """'80%  (▲ +12% vs. prior 68%)' for stats/report (issue #17)."""
    if d.previous is None:
        return f"{d.current.pct}%  (no prior session)"
    arrow = {"up": "▲", "down": "▼", "same": "→"}[d.direction]
    sign = f"+{d.points}" if d.points > 0 else str(d.points)
    if d.points == 0:
        return f"{d.current.pct}%  (→ same as prior)"
    return f"{d.current.pct}%  ({arrow} {sign}% vs. prior {d.previous.pct}%)"


# Column widths for the worst-items table
_WDE = 38   # de_display
_WEN = 30   # en


def _print_worst_items(rows: list[dict], days: int, n: int) -> None:
    """Render the worst-N items table."""
    header = (
        f"{'#':>2}  {'ID':>4}  {'de':<{_WDE}}  {'en':<{_WEN}}  "
        f"{'acc':>4}  {'att':>3}  {'NM':>3}  last seen"
    )
    sep = "─" * len(header)
    typer.echo(f"Worst {n} items  [last {days} days]")
    typer.echo(sep)
    typer.echo(header)
    typer.echo(sep)
    if not rows:
        typer.echo("   (no data yet — run some practice sessions first)")
    for rank, row in enumerate(rows, start=1):
        typer.echo(
            f"{rank:>2}  {row['id']:>4}  "
            f"{_trunc(row['de_display'], _WDE):<{_WDE}}  "
            f"{_trunc(row['en'], _WEN):<{_WEN}}  "
            f"{row['acc_window']:>4.2f}  "
            f"{row['attempts_window']:>3}  "
            f"{row['near_miss_window']:>3}  "
            f"{_fmt_ts(row['last_seen'])}"
        )
    typer.echo("")


# Column widths for the most-missed table
_WDE_MM = 38


def _print_most_missed(rows: list[dict]) -> None:
    """Render the all-time most-missed add-on table."""
    from german_pipeline.storage import _MOST_MISSED_MIN_ATTEMPTS
    header = (
        f"{'#':>2}  {'ID':>4}  {'de':<{_WDE_MM}}  "
        f"{'misses':>6}  {'total':>5}  {'acc':>6}"
    )
    sep = "─" * len(header)
    typer.echo(
        f"Most missed  [all time, top {len(rows) or 5}, "
        f"≥{_MOST_MISSED_MIN_ATTEMPTS} attempts]"
    )
    typer.echo(sep)
    typer.echo(header)
    typer.echo(sep)
    if not rows:
        typer.echo(
            f"   (no items yet with ≥{_MOST_MISSED_MIN_ATTEMPTS} attempts)"
        )
    for rank, row in enumerate(rows, start=1):
        typer.echo(
            f"{rank:>2}  {row['id']:>4}  "
            f"{_trunc(row['de_display'], _WDE_MM):<{_WDE_MM}}  "
            f"{row['miss_count']:>6}  "
            f"{row['total_attempts']:>5}  "
            f"{_fmt_rate(row['acc_alltime']):>6}"
        )
    typer.echo("")


def _choose_focus_mode(metrics: dict) -> tuple:
    """Apply the focus heuristic and return ``(mode, n, rationale)``."""
    art_rate = metrics["article_error_rate"]
    nm_rate  = metrics["near_miss_rate"]
    acc      = metrics["acc"]
    art_att  = metrics["article_attempts"]

    if art_att >= 5 and art_rate >= 0.25:
        return PracticeMode.articles, 15, f"high article error rate ({art_rate:.0%} ≥ 25%)"
    if nm_rate >= 0.20:
        return PracticeMode.cloze, 10, f"high near-miss rate ({nm_rate:.0%} ≥ 20%)"
    if acc < 0.70:
        return PracticeMode.translate, 15, f"low overall accuracy ({acc:.0%} < 70%)"
    return PracticeMode.mixed, 15, "no specific weakness detected"


def _print_focus_summary(
    metrics: dict, days: int, source: str,
    mode: "PracticeMode", n: int, rationale: str,
) -> None:
    """Render the focus-analysis metrics block."""
    att      = metrics["attempts"]
    nm       = metrics["near_miss_count"]
    nm_rate  = metrics["near_miss_rate"]
    art      = metrics["article_attempts"]
    art_w    = metrics["article_wrong"]
    art_rate = metrics["article_error_rate"]

    nm_note  = f"({_fmt_rate(nm_rate)} of attempts)" if att  else "(—)"
    art_note = f"({_fmt_rate(art_rate)} error rate)"  if art else "(—)"

    typer.echo(
        f"\n📈 Focus analysis  [last {days} days, source: {source}]\n"
        f"   {'─' * 46}\n"
        f"   Attempts         : {att}\n"
        f"   Accuracy         : {_fmt_rate(metrics['acc'])}\n"
        f"   Near misses      : {nm}  {nm_note}\n"
        f"   Article attempts : {art}\n"
        f"   Article errors   : {art_w}  {art_note}\n"
        f"\n▶ Chosen mode: {mode.value}  [{n} questions]  — {rationale}\n"
    )


def _auto_resolve_source(con, source, source_prefix, language=None):
    """Auto-select the latest pipeline source when no filter is provided.

    With *language* (issue #131), the latest import that has items in that
    language: German stats are not narrowed to a French file, or the reverse.

    If both *source* and *source_prefix* are ``None``:

    1. Resolve the most recently imported pipeline source (prefers imports
       ledger, falls back to ``vocab_items``).
    2. Check whether ``vocab_items`` has any rows for that source.

       * **Has rows** → return ``(latest_source, None)`` and print
         ``Using source: …``.
       * **Empty** (the import was all duplicates / inserted=0) → fall back
         to ``source_prefix='pipeline:'`` (all pipeline vocab) and print a
         one-line note explaining why.

    If either *source* or *source_prefix* is already set by the caller, they
    are returned unchanged with no auto-resolution or note printed.

    Exits with code 1 if no pipeline sources exist at all.
    """
    if source is None and source_prefix is None:
        latest = storage.get_latest_pipeline_source(con, language)
        if latest is None:
            typer.echo(
                "❌ No pipeline sources found in DB.  "
                "Run `python cli.py import-table --format pipeline ...` first.",
                err=True,
            )
            raise typer.Exit(code=1)
        typer.echo(f"Using source: {latest}")
        if storage.count_vocab_for_source(con, latest) == 0:
            typer.echo(
                "   Note: latest import contained only duplicates; "
                "using all pipeline vocab (--source-prefix pipeline:) for practice/stats/report."
            )
            return None, "pipeline:"
        return latest, None
    return source, source_prefix


def _parse_mcq_choice(raw: str, n_choices: int) -> int | None:
    """Parse a user's MCQ response to a 0-based choice index.

    Accepts letter labels (``A``–``D``, case-insensitive) or numeric labels
    (``1``–``4``).  Returns ``None`` for any unrecognised input.
    """
    r = raw.strip().upper()
    # Letter input: A / B / C / D
    if len(r) == 1 and r in "ABCD"[:n_choices]:
        return ord(r) - ord("A")
    # Numeric input: 1 / 2 / 3 / 4
    if r.isdigit():
        idx = int(r) - 1
        if 0 <= idx < n_choices:
            return idx
    return None


@app.callback()
def _callback() -> None:
    """German vocabulary practice pipeline CLI."""


@app.command("init")
def init(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file to create or re-use.",
        show_default=True,
    ),
) -> None:
    """Initialise the practice-pipeline database (creates tables if needed)."""
    db.parent.mkdir(parents=True, exist_ok=True)

    con = storage.connect(db)
    try:
        storage.init_db(con)
        tables = storage.list_tables(con)
    finally:
        con.close()

    typer.echo(f"✅ DB ready: {db.resolve()}")
    typer.echo(f"   Tables : {', '.join(tables)}")


@app.command("llm-check")
def llm_check() -> None:
    """Check that the OpenAI key and configured models work (one tiny request each)."""
    from german_pipeline import llm

    all_ok = True
    checked: set[str] = set()
    for purpose in ("default", "agent", "fast"):
        model = llm.model_for(purpose)
        if model in checked:
            continue
        checked.add(model)
        res = llm.check_connection(purpose)
        mark = "✅" if res["ok"] else "❌"
        typer.echo(f"{mark} {purpose:<7} {model}: {res['message']}")
        all_ok &= res["ok"]
        if res["kind"] in ("auth", "config", "quota", "network"):
            break  # same problem for every model; no point repeating it
    if not all_ok:
        raise typer.Exit(code=1)


@app.command("word-tree-audio")
def word_tree_audio(
    dry_run: bool = typer.Option(False, "--dry-run", help="List what would be generated; call nothing."),
    force: bool = typer.Option(False, "--force", help="Regenerate every file (e.g. after changing the voice)."),
    prune: bool = typer.Option(False, "--prune", help="Delete audio files no current text uses."),
    recheck: bool = typer.Option(False, "--recheck", help="Verify existing files too; regenerate those that fail."),
    tries: int = typer.Option(4, "--tries", min=1, help="Attempts per clip until it is heard as the right German."),
    no_verify: bool = typer.Option(False, "--no-verify", help="Skip the speech-recognition check (cheaper)."),
    redo: list[str] = typer.Option([], "--redo", help="Re-record this text (repeatable), e.g. --redo erziehen."),
) -> None:
    """Generate German audio for every word-tree verb and example sentence.

    Only text without an audio file is sent to the TTS model, so re-running
    after editing word_trees/data.js is cheap. Each new clip is transcribed
    back to check it is heard as the right German word, and regenerated if
    not. Model and voice come from OPENAI_TTS_MODEL / OPENAI_TTS_VOICE in .env.
    """
    from german_pipeline import llm, tts

    texts = tts.speakable_texts(tts.load_trees())
    typer.echo(f"{len(texts)} texts · model {tts.tts_model()} · voice {tts.tts_voice()}"
               + ("" if no_verify else f" · verified, up to {tries} tries"))
    try:
        report = tts.generate(texts, verify=None if no_verify else tts.openai_verify, tries=tries,
                              force=force, recheck=recheck, redo=redo, prune=prune, dry_run=dry_run,
                              on_progress=None if dry_run else typer.echo)
    except ValueError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)
    except llm.LLMError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)
    verb = "Would create" if dry_run else "Created"
    typer.echo(f"{verb} {len(report.created)}, already present {report.skipped}"
               + (f", removed {len(report.removed)}" if report.removed else "")
               + (f", {report.retried} retries" if report.retried else ""))
    if dry_run:
        for t in report.created:
            typer.echo(f"  + {t}")
    if report.unverified:
        typer.echo(f"⚠️  {len(report.unverified)} clips never passed the check; kept the best attempt. "
                   "Listen to these (recognition can also be wrong on short words):")
        for t, heard in report.unverified.items():
            typer.echo(f"  {t}  ->  heard: {heard}")
    if report.failed:
        typer.echo(f"❌ {len(report.failed)} failed (the app uses the browser voice for these):", err=True)
        for t, err in report.failed.items():
            typer.echo(f"  {t}: {err}", err=True)
        raise typer.Exit(code=1)


@app.command("import-word-trees")
def import_word_trees(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite database file.",
                            show_default=True),
    dry_run: bool = typer.Option(False, "--dry-run",
                                 help="Show what would be inserted/updated; write nothing."),
    no_backup: bool = typer.Option(False, "--no-backup",
                                   help="Skip the DB backup before a real run."),
) -> None:
    """Import the word-tree verbs (word_trees/data.js) as practice items.

    Each prefixed verb becomes a vocab item under the 'word_trees' source with
    its curated example sentence for the gap-fill drill. Re-running updates
    changed verbs and never duplicates them. Practise them with
    --source word_trees (or 'All sources' in the app).
    """
    from german_pipeline import word_trees

    try:
        rows = word_trees.vocab_rows()
    except (RuntimeError, OSError) as exc:
        typer.echo(f"❌ Could not read word_trees/data.js: {exc}", err=True)
        raise typer.Exit(code=1)

    if dry_run:
        if not db.exists():
            typer.echo(f"❌ DB not found: {db}", err=True)
            raise typer.Exit(code=1)
        con = _open_readonly(db)
    else:
        db.parent.mkdir(parents=True, exist_ok=True)
        if db.exists() and not no_backup:
            typer.echo(f"💾 Backup: {_backup_db(db, 'before-word-trees')}")
        con = storage.connect(db)
    try:
        if not dry_run:
            storage.init_db(con)
        report = word_trees.import_vocab(con, rows, dry_run=dry_run)
        if not dry_run and (report.inserted or report.updated):
            data_js = word_trees.DATA_JS
            storage.record_import(
                con, ts=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                file_path=str(data_js.relative_to(word_trees.ROOT)),
                file_mtime=data_js.stat().st_mtime,
                file_hash=hashlib.sha256(data_js.read_bytes()).hexdigest(),
                format="word_trees", source=word_trees.SOURCE, rows_read=len(rows),
                inserted=len(report.inserted), updated=len(report.updated),
                skipped=report.unchanged)
    finally:
        con.close()

    head = "🔍 Dry run — nothing written" if dry_run else "✅ Imported"
    typer.echo(f"{head}: {len(rows)} word-tree verbs → source '{word_trees.SOURCE}'")
    typer.echo(f"   {'Would insert' if dry_run else 'Inserted':<12} : {len(report.inserted)}")
    typer.echo(f"   {'Would update' if dry_run else 'Updated':<12} : {len(report.updated)}")
    typer.echo(f"   {'Unchanged':<12} : {report.unchanged}")
    if dry_run:
        for w in report.inserted:
            typer.echo(f"  + {w}")
        for w in report.updated:
            typer.echo(f"  ~ {w}")
    if report.updated and not dry_run:
        typer.echo("   Changed: " + ", ".join(report.updated))
    if report.missing:
        typer.echo(f"   ⚠️  In the DB but no longer in data.js (kept): {', '.join(report.missing)}")
    if report.elsewhere:
        typer.echo(f"   ℹ️  Also in other sources ({len(report.elsewhere)}): "
                   + ", ".join(f"{w} [{s}]" for w, s in report.elsewhere))


@app.command("import-table")
def import_table(
    path: Path = typer.Option(
        ...,
        "--path",
        help="File to import (.tsv, .csv, or .xlsx). Must exist.",
    ),
    source: str = typer.Option(
        ...,
        "--source",
        help=(
            "Short provenance label (e.g. 'teams_01').  "
            "The format name is automatically prepended as a namespace prefix "
            "before storing (e.g. 'pipeline:teams_01'), unless the label "
            "already starts with a known prefix."
        ),
    ),
    fmt: ImportFormat = typer.Option(
        ImportFormat.pipeline,
        "--format",
        help=(
            "Input file format.\n\n"
            "'pipeline' (default): requires a header row containing at least "
            "'Deutsch' and 'Englisch'. Supports .tsv, .csv, and .xlsx. "
            "Full preferred set: Deutsch | Deutsch mit Artikel | Englisch | "
            "Afrikaans | Wortart / Genus / Hinweise. "
            "Extra columns (e.g. Front, Back) are ignored. "
            "Common header variants are normalised automatically "
            "(e.g. 'English' → 'Englisch', 'Wortart/Genus/Hinweise' → canonical form). "
            "Errors with detected vs. missing headers if required columns are absent.\n\n"
            "'anki': expects a headerless two-column TSV/CSV (Front / Back). "
            "Back is stored verbatim — no em-dash parsing. "
            "Not supported for .xlsx. "
            "Errors if any non-empty row has a column count other than 2."
        ),
        show_default=True,
    ),
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
) -> None:
    """Import a TSV/CSV/XLSX vocabulary file into the practice-pipeline DB."""
    if not path.exists():
        typer.echo(f"❌ File not found: {path}", err=True)
        raise typer.Exit(code=1)

    # ── Hash + mtime (used for imports ledger; computed before file parse) ─
    file_hash  = _hash_file(path)
    file_mtime = path.stat().st_mtime

    # ── Read and validate file ────────────────────────────────────────────
    try:
        rows = ingest_export.read_table(path, fmt=fmt.value)
    except ValueError as exc:
        typer.echo(f"❌ {exc}", err=True)
        raise typer.Exit(code=1)

    if not rows:
        typer.echo("⚠️  No rows found in the file — nothing to import.")
        raise typer.Exit(code=0)

    # ── Apply source-label convention ─────────────────────────────────────
    stored_source = _prefixed_source(source, fmt)

    # ── Connect (and ensure schema exists) ────────────────────────────────
    db.parent.mkdir(parents=True, exist_ok=True)
    con = storage.connect(db)
    try:
        storage.init_db(con)   # idempotent — safe even if tables already exist
        inserted, updated = ingest_export.upsert_vocab_items(con, rows, stored_source)
        total = con.execute("SELECT COUNT(*) FROM vocab_items").fetchone()[0]
        # ── Record in imports ledger (idempotent) ──────────────────────────
        storage.record_import(
            con,
            ts=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            file_path=str(path.resolve()),
            file_mtime=file_mtime,
            file_hash=file_hash,
            format=fmt.value,
            source=stored_source,
            rows_read=len(rows),
            inserted=inserted,
            updated=updated,
            skipped=len(rows) - inserted - updated,
        )
    finally:
        con.close()

    # ── Report ────────────────────────────────────────────────────────────
    typer.echo(f"✅ Import complete: {path.name}  [format={fmt.value}]")
    typer.echo(f"   Source label : {stored_source}")
    typer.echo(f"   Rows read    : {len(rows)}")
    typer.echo(f"   Inserted     : {inserted}")
    typer.echo(f"   Updated      : {updated}")
    typer.echo(f"   Skipped (dup): {len(rows) - inserted - updated}")
    typer.echo(f"   Total in DB  : {total}")


@app.command("import-latest")
def import_latest(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    dir: Path = typer.Option(
        Path("output"),
        "--dir",
        help=f"Directory to search for {_FULL_VOCAB_GLOB} files.",
        show_default=True,
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print the file that would be imported without modifying the DB.",
        is_flag=True,
    ),
) -> None:
    """Import the newest *_full_vocab_export.xlsx from --dir (idempotent)."""
    # ── Locate candidates ─────────────────────────────────────────────────
    if not dir.is_dir():
        typer.echo(f"❌ Directory not found: {dir}", err=True)
        raise typer.Exit(code=1)

    candidates = sorted(
        dir.glob(_FULL_VOCAB_GLOB),
        key=lambda p: (p.stat().st_mtime, p.stem),
        reverse=True,
    )

    if not candidates:
        typer.echo(
            f"❌ No files matching '{_FULL_VOCAB_GLOB}' found in {dir}.\n"
            f"   Run the vocab export pipeline first to generate a full_vocab_export.xlsx.",
            err=True,
        )
        raise typer.Exit(code=1)

    path = candidates[0]
    stem = path.stem   # e.g. "2025-07-19_12-57_full_vocab_export"
    stored_source = _prefixed_source(stem, ImportFormat.pipeline)

    # ── Hash + mtime (computed before dry-run exit so they are always ready) ─
    file_hash  = _hash_file(path)
    file_mtime = path.stat().st_mtime

    # ── Dry-run ───────────────────────────────────────────────────────────
    if dry_run:
        typer.echo(f"Would import : {path}")
        typer.echo(f"Source label : {stored_source}")
        raise typer.Exit(code=0)

    # ── Connect and init DB (idempotent) ──────────────────────────────────
    db.parent.mkdir(parents=True, exist_ok=True)
    con = storage.connect(db)
    try:
        storage.init_db(con)

        # ── Dedupe guard — check imports ledger first, vocab_items fallback ─
        already = con.execute(
            "SELECT 1 FROM imports WHERE source = ? LIMIT 1",
            (stored_source,),
        ).fetchone()
        if not already:
            # Legacy fallback: source may have been imported before the ledger
            # existed (pre-Step-14 databases).
            already = con.execute(
                "SELECT 1 FROM vocab_items WHERE source = ? LIMIT 1",
                (stored_source,),
            ).fetchone()
        if already:
            typer.echo(f"Already imported: {stored_source}  (from {path})")
            raise typer.Exit(code=0)

        # ── Parse file ─────────────────────────────────────────────────────
        try:
            rows = ingest_export.read_table(path, fmt="pipeline")
        except ValueError as exc:
            typer.echo(f"❌ {exc}", err=True)
            raise typer.Exit(code=1)

        if not rows:
            typer.echo("⚠️  No rows found in the file — nothing to import.")
            raise typer.Exit(code=0)

        # ── Upsert ─────────────────────────────────────────────────────────
        inserted, updated = ingest_export.upsert_vocab_items(con, rows, stored_source)
        total = con.execute("SELECT COUNT(*) FROM vocab_items").fetchone()[0]

        # ── Record in imports ledger (always, even when inserted=0) ────────
        storage.record_import(
            con,
            ts=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            file_path=str(path.resolve()),
            file_mtime=file_mtime,
            file_hash=file_hash,
            format="pipeline",
            source=stored_source,
            rows_read=len(rows),
            inserted=inserted,
            updated=updated,
            skipped=len(rows) - inserted - updated,
        )

    finally:
        con.close()

    # ── Report ────────────────────────────────────────────────────────────
    typer.echo(f"✅ Import complete: {path.name}")
    typer.echo(f"   Source label : {stored_source}")
    typer.echo(f"   Rows read    : {len(rows)}")
    typer.echo(f"   Inserted     : {inserted}")
    typer.echo(f"   Updated      : {updated}")
    typer.echo(f"   Skipped (dup): {len(rows) - inserted - updated}")
    typer.echo(f"   Total in DB  : {total}")


@app.command("import-dir")
def import_dir(
    dir: Path = typer.Option(
        ...,
        "--dir",
        help="Directory to scan for matching files.",
    ),
    fmt: ImportFormat = typer.Option(
        ...,
        "--format",
        help="Input file format: 'pipeline' (.xlsx/.csv/.tsv) or 'anki' (.tsv/.csv).",
    ),
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    pattern: Optional[str] = typer.Option(
        None,
        "--pattern",
        help=(
            "Glob pattern to match files. "
            f"Default for pipeline: '{_DEFAULT_PIPELINE_PATTERN}'. "
            f"Default for anki: '{_DEFAULT_ANKI_PATTERN}'."
        ),
    ),
    recursive: bool = typer.Option(
        False,
        "--recursive",
        is_flag=True,
        help="Recurse into subdirectories when collecting files.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        is_flag=True,
        help="Print planned file list and derived sources without touching the DB.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="Maximum number of files to process (applied after sorting).",
    ),
    continue_on_error: bool = typer.Option(
        False,
        "--continue-on-error",
        is_flag=True,
        help="Log parse/import errors and continue; default is to stop on first error.",
    ),
    source_prefix: Optional[str] = typer.Option(
        None,
        "--source-prefix",
        help=(
            "Optional string prepended to each derived label with '__' separator "
            "(e.g. '--source-prefix bulk_2026_03' → 'pipeline:bulk_2026_03__<stem>')."
        ),
    ),
    derive_source: DeriveSource = typer.Option(
        DeriveSource.stem,
        "--derive-source",
        help=(
            "Strategy for deriving the source label from each file path. "
            "'stem': file stem (no extension). "
            "'relative': relative path from --dir with separators replaced by '__'."
        ),
        show_default=True,
    ),
    since: Optional[str] = typer.Option(
        None,
        "--since",
        help=(
            "Only include files whose mtime >= cutoff. "
            "Formats: '7d', '48h', '2026-02-20', '2026-02-20T14:30'. "
            "See --since-tz to control timezone for date/datetime values."
        ),
    ),
    since_tz: str = typer.Option(
        "local",
        "--since-tz",
        help="Timezone for interpreting --since date/datetime values: 'local' or 'utc'.",
        show_default=True,
    ),
) -> None:
    """Bulk-import all matching files from a directory (deterministic, idempotent)."""

    # ── Validate directory ────────────────────────────────────────────────
    if not dir.is_dir():
        typer.echo(f"❌ Directory not found: {dir}", err=True)
        raise typer.Exit(code=1)

    # ── Validate --since-tz ───────────────────────────────────────────────
    if since_tz not in ("local", "utc"):
        typer.echo(f"❌ --since-tz must be 'local' or 'utc', got: {since_tz!r}", err=True)
        raise typer.Exit(code=1)

    # ── Parse --since into a cutoff epoch ────────────────────────────────
    cutoff_epoch: Optional[float] = None
    if since is not None:
        try:
            cutoff_epoch = _parse_since(since, since_tz)
        except ValueError as exc:
            typer.echo(f"❌ {exc}", err=True)
            raise typer.Exit(code=1)
        cutoff_dt_str = datetime.fromtimestamp(cutoff_epoch).strftime("%Y-%m-%d %H:%M:%S")
        typer.echo(f"Cutoff (--since {since!r}): {cutoff_dt_str} local")

    # ── Resolve effective glob pattern ────────────────────────────────────
    effective_pattern = pattern or (
        _DEFAULT_PIPELINE_PATTERN if fmt == ImportFormat.pipeline else _DEFAULT_ANKI_PATTERN
    )

    # ── Collect matching files ────────────────────────────────────────────
    glob_fn = dir.rglob if recursive else dir.glob
    all_files = list(glob_fn(effective_pattern))

    if not all_files:
        typer.echo(
            f"❌ No files matching '{effective_pattern}' found in {dir}.\n"
            f"   Use --pattern to change the pattern, or --recursive to search subdirectories.",
            err=True,
        )
        raise typer.Exit(code=1)

    # ── Sort: mtime DESC, then path ASC as stable tie-break ──────────────
    all_files.sort(key=lambda p: (-p.stat().st_mtime, str(p)))
    typer.echo(f"Found {len(all_files)} file(s) matching '{effective_pattern}' in {dir}.")

    # ── Apply --since mtime filter ────────────────────────────────────────
    if cutoff_epoch is not None:
        before_count = len(all_files)
        all_files = [p for p in all_files if p.stat().st_mtime >= cutoff_epoch]
        excluded = before_count - len(all_files)
        if excluded:
            typer.echo(f"   Excluded {excluded} file(s) with mtime before cutoff.")
        if not all_files:
            typer.echo(
                f"❌ No files remain after applying --since {since!r} "
                f"(cutoff: {cutoff_dt_str}).\n"
                f"   Pattern: '{effective_pattern}'",
                err=True,
            )
            raise typer.Exit(code=1)

    # ── Apply --limit ─────────────────────────────────────────────────────
    candidates = all_files[:limit] if limit is not None else all_files
    if limit is not None and len(all_files) > limit:
        typer.echo(f"   Limiting to first {limit} file(s) (--limit).")

    # ── Dry-run: print plan and exit ──────────────────────────────────────
    if dry_run:
        typer.echo("\nDry-run — no DB changes will be made:")
        for p in candidates:
            raw_label = _derive_label(p, dir, derive_source)
            if source_prefix:
                raw_label = f"{source_prefix}__{raw_label}"
            stored_source = _prefixed_source(raw_label, fmt)
            mtime_str = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            typer.echo(f"  {p}  →  {stored_source}  (mtime: {mtime_str})")
        raise typer.Exit(code=0)

    # ── Connect and ensure schema ─────────────────────────────────────────
    db.parent.mkdir(parents=True, exist_ok=True)
    con = storage.connect(db)

    n_processed         = 0
    skipped_ledger      = 0   # files skipped pre-parse via ledger dedup
    n_failed            = 0
    rows_read_total     = 0
    inserted_total      = 0
    updated_total       = 0
    skipped_r_total     = 0

    try:
        storage.init_db(con)

        for p in candidates:
            raw_label = _derive_label(p, dir, derive_source)
            if source_prefix:
                raw_label = f"{source_prefix}__{raw_label}"
            stored_source = _prefixed_source(raw_label, fmt)

            try:
                result = _import_one_file(con, p, fmt, stored_source)
            except Exception as exc:
                n_failed += 1
                if continue_on_error:
                    typer.echo(f"   ⚠️  {p.name}: {exc} — skipping.")
                    continue
                typer.echo(f"❌ {p.name}: {exc}", err=True)
                raise typer.Exit(code=1)

            if result.already_imported:
                skipped_ledger += 1
                typer.echo(f"   ↩  Already imported: {stored_source}  ({p.name})")
            else:
                n_processed     += 1
                rows_read_total += result.rows_read
                inserted_total  += result.inserted
                updated_total   += result.updated
                skipped_r_total += result.skipped_rows
                typer.echo(
                    f"   ✅ {p.name}  →  {stored_source}"
                    f"  (read={result.rows_read},"
                    f" ins={result.inserted},"
                    f" upd={result.updated},"
                    f" dup={result.skipped_rows})"
                )

        total_in_db = con.execute("SELECT COUNT(*) FROM vocab_items").fetchone()[0]

    finally:
        con.close()

    # ── Summary ───────────────────────────────────────────────────────────
    typer.echo("\n── import-dir summary " + "─" * 40)
    typer.echo(f"   Files matched        : {len(all_files)}")
    typer.echo(f"   Files processed      : {n_processed}")
    typer.echo(f"   Skipped w/o parsing  : {skipped_ledger}  (ledger dedup)")
    if n_failed:
        typer.echo(f"   Import failures      : {n_failed}")
    typer.echo(f"   Rows read (total)    : {rows_read_total}")
    typer.echo(f"   Inserted (total)     : {inserted_total}")
    typer.echo(f"   Updated (total)      : {updated_total}")
    typer.echo(f"   Skipped rows (total) : {skipped_r_total}")
    typer.echo(f"   Total items in DB    : {total_in_db}")


@app.command("practice")
def practice(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    n: Optional[int] = typer.Option(
        None,
        "--n",
        help=(
            "Maximum number of questions.  Default: the rest of today's plan; "
            "10 with --extra."
        ),
        min=1,
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        help=(
            "Exact source label (e.g. 'pipeline:teams_01').  Narrows today's "
            "plan to that source, as GET /queue does; with --extra, filters "
            "the extra items.  Mutually exclusive with --source-prefix."
        ),
    ),
    source_prefix: Optional[str] = typer.Option(
        None,
        "--source-prefix",
        help=(
            "Source prefix filter: selects items where source LIKE "
            "'{prefix}%%'.  Narrows today's plan (default: all sources).  "
            "With --extra the default is the latest pipeline source; use "
            "'pipeline:' or 'anki:' to switch buckets.  "
            "Mutually exclusive with --source."
        ),
    ),
    seed: Optional[int] = typer.Option(
        None,
        "--seed",
        help=(
            "Integer seed for reproducible drills (and, with --extra, item "
            "ordering).  Omit for a non-deterministic session."
        ),
    ),
    mode: PracticeMode = typer.Option(
        PracticeMode.mixed,
        "--mode",
        help=(
            "Preferred drill types.  "
            "'mixed' (default): all drill types.  "
            "'translate': English → German (en_to_de) only.  "
            "'articles': article-recall drills only (article / mcq_article).  "
            "'cloze': fill-in-the-blank drills only.  "
            "'mcq': multiple-choice drills only (mcq_en_to_de / mcq_article).  "
            "Today's plan never skips an item: one that fits no drill of the "
            "mode gets another drill type.  With --extra, non-mixed modes fetch "
            "up to n×3 candidates and skip ineligible items."
        ),
        show_default=True,
    ),
    extra: bool = typer.Option(
        False,
        "--extra",
        help=(
            "Keep going: optional practice beyond today's plan (ready and weak "
            "items; --n questions, latest pipeline source by default)."
        ),
        is_flag=True,
    ),
) -> None:
    """Practise today's plan (or extra items with --extra) and log every attempt.

    Without --extra this asks the same items, in the same order, as the
    Practice page and ``GET /queue``: reviews up to the daily goal (a warm-up
    first after a break) with new words mixed in, up to the daily cap.
    """
    # ── Validate mutually-exclusive filters ───────────────────────────────
    if source and source_prefix:
        typer.echo(
            "❌ --source and --source-prefix are mutually exclusive.", err=True
        )
        raise typer.Exit(code=1)

    # ── Connect ───────────────────────────────────────────────────────────
    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)

    con = storage.connect(db)

    try:
        # Creates / seeds the review schedule on first run (no-op afterwards)
        storage.init_db(con)
        allowed_types = _MODE_ALLOWED_TYPES[mode]
        rng = random.Random(seed)   # seed=None gives a non-deterministic RNG
        notes = f"  [mode={mode.value}]" if mode != PracticeMode.mixed else ""
        notes += f"  (seed={seed})" if seed is not None else ""
        # Daily streak (issue #11): reads attempts only, never touches the RNG.
        day_streak = streak_mod.get_streak(con)
        typer.echo(f"🔥 {streak_mod.message(day_streak)}")
        typer.echo(_goal_line(goals_mod.status(con), day_streak))
        if extra:
            _practice_extra(con, n or 10, source, source_prefix, seed, mode,
                            allowed_types, rng, notes)
        else:
            _practice_plan(con, n, source, source_prefix, allowed_types, rng, notes)
    finally:
        con.close()


def _plan_label(source: Optional[str], source_prefix: Optional[str]) -> str:
    """'today's plan', with the source filter when one is given."""
    if source:
        return f"today’s plan ({source})"
    if source_prefix:
        return f"today’s plan ({source_prefix}*)"
    return "today’s plan"


def _practice_plan(con, n, source, source_prefix, allowed_types, rng, notes) -> None:
    """Today's plan (issue #62): same plan, order and drills as ``GET /queue``.

    Wording follows issue #59: no "overdue", no backlog size.
    """
    plan = daily_plan.today_plan(con, source=source, source_prefix=source_prefix)
    label = _plan_label(source, source_prefix)

    if plan.done_for_today:
        if plan.done_today:
            s = "s" if plan.done_today != 1 else ""
            typer.echo(f"🎉 Done for today. You practised {plan.done_today} item{s} today.")
        else:
            typer.echo("🎉 Nothing planned for today: no words are ready and no new words are left.")
        typer.echo("   Anything more is a bonus: `python cli.py practice --extra` to keep going.")
        return

    if plan.welcome_back and not plan.done_today:
        typer.echo("👋 Welcome back! Today starts with a few words you know well, and no "
                   "new words — just a gentle restart. The rest is spread over the next days.")
    parts = []
    if plan.reviews_left:
        parts.append(f"{plan.reviews_left} to review")
    if plan.new_left:
        parts.append(f"{plan.new_left} new")
    started = f" · {plan.done_today} done so far" if plan.done_today else ""
    typer.echo(f"{label[0].upper() + label[1:]}: {' · '.join(parts)}{started}.")

    pool = daily_plan.plan_items(con, plan)
    items = pool[:n] if n else pool
    typer.echo(f"\n🎓 Practice session — {len(items)} question(s){notes}\n")

    def pick(item):
        # Same calls, in the same order, as GET /queue: same drills for a seed.
        return drills.pick_plan_drill(item, pool, rng, allowed_types)

    result = _ask_items(con, items, len(items), len(items), pick)
    _print_session_summary(con, result, source=source, source_prefix=source_prefix)

    after = daily_plan.today_plan(con, source=source, source_prefix=source_prefix)
    if plan.welcome_back and result.answered:
        typer.echo(f"👋 Welcome back! You still remembered {result.n_correct} of {result.answered}.")
    if after.done_for_today:
        typer.echo("🎉 Done for today. Anything more is a bonus "
                   "(`python cli.py practice --extra`).")
    else:
        left = after.remaining
        s = "s" if left != 1 else ""
        typer.echo(f"{left} item{s} left in {label} — whenever you like.")


def _practice_extra(con, n, source, source_prefix, seed, mode, allowed_types, rng, notes) -> None:
    """Keep going: ready and weak items beyond today's plan (the pre-#62 session)."""
    # ── Auto-select source when no filter provided ─────────────────────
    source, source_prefix = _auto_resolve_source(con, source, source_prefix)
    is_mixed = mode == PracticeMode.mixed

    # Non-mixed modes fetch extra candidates because some items will be
    # skipped when they are ineligible for the requested drill type.
    fetch_n = n if is_mixed else n * 3

    # ── Adaptive item selection via storage helper ─────────────────────
    items = storage.select_practice_items(
        con,
        fetch_n,
        source=source or None,
        source_prefix=source_prefix if source_prefix is not None else None,
        default_pipeline_only=(source is None and source_prefix is None),
        seed=seed,
    )

    if not items:
        typer.echo("⚠️  No vocab items found for the given filter — nothing to practice.")
        raise typer.Exit(code=0)

    # Mixed: show the actual item count (may be < n when DB is small).
    # Non-mixed: show the target n; actual count is determined during the loop.
    display_n = len(items) if is_mixed else n
    typer.echo(f"\n🎓 Practice session — {display_n} question(s){notes}\n")

    def pick(item):
        return drills.pick_drill_with_pool(item, items, rng, allowed_types)

    result = _ask_items(con, items, n, display_n, pick)

    if not is_mixed and result.answered < n:
        typer.echo(
            f"⚠️  Only {result.answered}/{n} questions generated — "
            f"not enough {mode.value!r}-eligible items in the pool.\n"
        )
    # Compare within the same items as this session (issue #17).
    if source:
        filt = {"source": source}
    else:
        filt = {"source_prefix": source_prefix if source_prefix is not None else "pipeline:"}
    _print_session_summary(con, result, **filt)


@dataclasses.dataclass
class _SessionResult:
    answered: int = 0
    n_correct: int = 0
    best_streak: int = 0
    correct_latencies: list = dataclasses.field(default_factory=list)
    xp_earned: int = 0          # issue #12
    xp_bonus: bool = False      # a cloze / article bonus was part of it
    #: Stored with every answer of this run (issue #17).
    session_id: str = dataclasses.field(default_factory=lambda: sessions_mod.new_session_id())


def _ask_items(con, items, n, display_n, pick) -> _SessionResult:
    """Ask up to *n* questions from *items* and log each answer.

    *pick(item)* returns a drill 5-tuple, or ``None`` to skip the item.
    New words of today's plan (``item["new"]``) are marked.
    """
    res = _SessionResult()
    hot_streak = 0
    q_num = 0   # questions shown so far (≤ n)

    for item in items:
        if q_num >= n:
            break

        result = pick(item)
        if result is None:
            continue   # item ineligible for this mode — try the next candidate

        q_num += 1
        drill_type, prompt, gold_answer, choices, correct_idx = result

        # ── Display prompt ─────────────────────────────────────────────
        new_note = "  ✨ new word" if item.get("new") else ""
        typer.echo(f"Q{q_num}/{display_n}  [{drill_type}]{new_note}")
        if drill_type == "cloze":
            typer.echo(f"  Fill in the blank: {prompt}")
        elif drill_type == "sep_verb":
            typer.echo(f"  {sep_verbs_mod.INSTRUCTION}")
            typer.echo(f"  {prompt}")
        elif drill_type == "grammar_form":
            typer.echo(f"  {explainers_mod.instruction_for(item, drill_type) or ''}")
            typer.echo(f"  {prompt}")
        elif drill_type == contrast_mod.DRILL_TYPE:
            typer.echo(f"  {contrast_mod.INSTRUCTION}")
            typer.echo(f"  {prompt}")
        elif drill_type in drills.MCQ_TYPES:
            if drill_type == "grammar_choice":
                typer.echo(f"  {explainers_mod.instruction_for(item, drill_type) or ''}")
            typer.echo(f"  {prompt}")
            for _i, _choice in enumerate(choices):    # choices is not None here
                typer.echo(f"    {'ABCD'[_i]}) {_choice}")
        else:
            typer.echo(f"  {prompt}")

        t_start = time.perf_counter()
        try:
            user_answer_raw = input("  > ").strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("\n\nSession interrupted — progress saved.")
            break
        latency_ms = int((time.perf_counter() - t_start) * 1000)
        res.answered += 1

        # ── Grade ──────────────────────────────────────────────────────
        if drill_type in drills.MCQ_TYPES:
            choice_idx = _parse_mcq_choice(user_answer_raw, len(choices))
            if choice_idx is None:
                # Unrecognised input — count as wrong
                is_correct  = False
                user_answer = user_answer_raw or "(no answer)"
                error_tags  = "mcq"
                similarity  = None
            else:
                is_correct  = (choice_idx == correct_idx)
                user_answer = f"{'ABCD'[choice_idx]}: {choices[choice_idx]}"
                if is_correct:
                    error_tags = ""
                elif drill_type == "mcq_article":
                    # "article" tag lets Step 7 selection pick up the signal
                    error_tags = "mcq article"
                else:
                    error_tags = "mcq"
                similarity = None
        else:
            user_answer = user_answer_raw
            is_correct, error_tags, similarity = grade_module.grade(
                drill_type, gold_answer, user_answer, item.get("language")
            )

        # ── Display result ─────────────────────────────────────────────
        if is_correct:
            badge = _latency_badge(latency_ms)
            typer.echo(f"  ✅ Correct!  {badge}" if badge else "  ✅ Correct!")
            if latency_ms > 0:
                res.correct_latencies.append(latency_ms)
            res.n_correct += 1
            hot_streak += 1
            res.best_streak = max(res.best_streak, hot_streak)
            if hot_streak == 3:
                typer.echo("  🔥 3 in a row!")
            elif hot_streak == 5:
                typer.echo("  🔥🔥 5 in a row! On fire!")
            elif hot_streak >= 10 and hot_streak % 5 == 0:
                typer.echo(f"  🔥🔥🔥 {hot_streak} in a row! Unstoppable!")
            typer.echo("")
        elif drill_type in drills.MCQ_TYPES:
            correct_str = choices[correct_idx]
            typer.echo(
                f"  ❌ Correct answer: {'ABCD'[correct_idx]}) {correct_str}\n"
            )
            hot_streak = 0
        elif error_tags == "near_miss":
            pct_score = int(similarity * 100) if similarity is not None else 0
            typer.echo(
                f"  ⚠️  Close ({pct_score}% match) — Expected: {gold_answer}\n"
            )
            hot_streak = 0
        else:
            typer.echo(f"  ❌ Expected: {gold_answer}\n")
            hot_streak = 0

        # Typo / umlaut-ß note (grade.feedback_note, shared with the API).
        note = grade_module.feedback_note(is_correct, error_tags, gold_answer, item=item)
        if note:
            typer.echo(f"  ✏️  {note}\n")

        # ── Log attempt + update the review schedule (srs.py) ─────────
        # Committed per answer.  latency_ms goes on to
        # srs.interval_days, the hook for TODO(srs-latency).
        # The daily goal is stored as met by record_attempt (issue #35).
        today = srs_mod.today()
        goal_met_before = goals_mod.met_on(con, today)
        storage.record_attempt(
            con,
            vocab_id=item["id"],
            drill_type=drill_type,
            prompt=prompt,
            user_answer=user_answer,
            is_correct=is_correct,
            error_tags=error_tags,
            latency_ms=latency_ms,
            on=today,
            session_id=res.session_id,
        )
        if not goal_met_before and goals_mod.met_on(con, today):
            typer.echo("  🎯 Daily goal reached!")
            st = streak_mod.get_streak(con, today=today)
            if st.freeze_earned_today:
                typer.echo(f"  🧊 You earned a streak freeze ({st.freezes} of {st.freeze_cap}).")
            typer.echo("")
        earned = xp_mod.attempt_xp(drill_type, is_correct, error_tags)
        res.xp_earned += earned
        res.xp_bonus = res.xp_bonus or (earned > 0 and xp_mod.has_bonus(drill_type))

    return res


def _print_session_summary(con, res: _SessionResult, source=None, source_prefix=None) -> None:
    answered = res.answered
    pct = int(res.n_correct / answered * 100) if answered else 0
    total_attempts = con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
    # Issue #17: vs. the previous session with ≥3 answers (same source filter);
    # sessions with fewer than 3 answers are not compared.
    delta = sessions_mod.delta(con, res.session_id, source=source, source_prefix=source_prefix)
    delta_line = f"   vs. last sess  : {delta.label()}\n" if delta else ""
    typer.echo(
        f"── Session complete ─────────────────────\n"
        f"   Score          : {res.n_correct}/{answered} correct ({pct}%)\n"
        f"{delta_line}"
        f"   Total attempts : {total_attempts} (all sessions)\n"
        f"   Best streak    : {res.best_streak}  🔥\n"
        f"{_avg_response_line(res.correct_latencies)}"
        f"{_xp_lines(con, res)}"
    )
    if res.answered:
        typer.echo(f"🔥 {streak_mod.message(streak_mod.get_streak(con))}\n")
    total = xp_mod.total_xp(con)
    new_level = xp_mod.level_up(total - res.xp_earned, total)
    if new_level:
        typer.echo(f"🎉 Level up!  You reached Level {new_level}.\n")


def _xp_lines(con, res: _SessionResult) -> str:
    """XP block of the session summary (issue #12)."""
    p = xp_mod.Progress(total=xp_mod.total_xp(con))
    bonus = "  (cloze/article bonus included)" if res.xp_bonus else ""
    return (
        f"   XP earned      : +{_fmt_xp(res.xp_earned)}{bonus}\n"
        f"   Total XP       : {_fmt_xp(p.total)}  →  Level {p.level} 🏅\n"
        f"   XP to next lvl : {_fmt_xp(p.to_next)}\n"
        f"   Daily goal     : {_goal_value(goals_mod.status(con))}\n"
    )


def _goal_value(g: "goals_mod.GoalStatus") -> str:
    """'12/20 today' or '20/20 today ✓' (issue #35)."""
    return f"{g.done}/{g.goal} today" + (" ✓" if g.met else "")


def _freeze_text(st: "streak_mod.Streak") -> str:
    """'1 streak freeze (of 2)' or when the next one comes (issue #35)."""
    return streak_mod.freeze_message(st)


def _check_language(language: str) -> None:
    if language not in languages_mod.codes():
        typer.echo(f"❌ Unknown language '{language}'. Known: {', '.join(languages_mod.codes())}.",
                   err=True)
        raise typer.Exit(code=1)


def _goal_line(g: "goals_mod.GoalStatus", st: "streak_mod.Streak") -> str:
    """Start-of-session line: today's goal and the streak freezes."""
    head = "🎯 Daily goal met" if g.met else "🎯 Daily goal"
    return f"{head}: {g.done}/{g.goal} today · 🧊 {_freeze_text(st)}"


@app.command("stats")
def stats(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    days: int = typer.Option(
        30,
        "--days",
        help="Look-back window in days.",
        show_default=True,
        min=1,
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        help=(
            "Exact source label to filter (e.g. 'pipeline:teams_01').  "
            "Mutually exclusive with --source-prefix."
        ),
    ),
    source_prefix: Optional[str] = typer.Option(
        None,
        "--source-prefix",
        help=(
            "Source prefix filter (e.g. 'pipeline:' or 'anki:').  "
            "Mutually exclusive with --source."
        ),
    ),
    language: str = typer.Option(
        "de",
        "--language",
        help="Language of the items, e.g. 'de' or 'fr' (issue #131).",
        show_default=True,
    ),
) -> None:
    """Show practice health metrics for the last N days."""
    _validate_source_opts(source, source_prefix)
    _check_language(language)

    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)

    cutoff = _cutoff_iso(days)

    con = storage.connect(db)
    try:
        source, source_prefix = _auto_resolve_source(con, source, source_prefix, language)
        if language != "de":
            typer.echo(f"Language: {languages_mod.get(language).name}")
        pipeline_only = source is None and source_prefix is None
        s = storage.query_stats(
            con,
            cutoff,
            source=source,
            source_prefix=source_prefix,
            default_pipeline_only=pipeline_only,
            language=language,
        )
        day_streak = streak_mod.get_streak(con)
        progress = _xp_progress(con)
        last_session = _last_session(con, source, source_prefix, pipeline_only, language)
    finally:
        con.close()

    _print_stats_block(s, days, day_streak=day_streak, progress=progress,
                       last_session=last_session)


@app.command("report")
def report(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    days: int = typer.Option(
        30,
        "--days",
        help="Look-back window in days.",
        show_default=True,
        min=1,
    ),
    n: int = typer.Option(
        20,
        "--n",
        help="Maximum number of worst items to display.",
        show_default=True,
        min=1,
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        help=(
            "Exact source label to filter (e.g. 'pipeline:teams_01').  "
            "Mutually exclusive with --source-prefix."
        ),
    ),
    source_prefix: Optional[str] = typer.Option(
        None,
        "--source-prefix",
        help=(
            "Source prefix filter (e.g. 'pipeline:' or 'anki:').  "
            "Mutually exclusive with --source."
        ),
    ),
    language: str = typer.Option(
        "de",
        "--language",
        help="Language of the items, e.g. 'de' or 'fr' (issue #131).",
        show_default=True,
    ),
) -> None:
    """Show a detailed breakdown of worst-performing items + most-missed all-time."""
    _validate_source_opts(source, source_prefix)
    _check_language(language)

    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)

    cutoff = _cutoff_iso(days)

    con = storage.connect(db)
    try:
        source, source_prefix = _auto_resolve_source(con, source, source_prefix, language)
        if language != "de":
            typer.echo(f"Language: {languages_mod.get(language).name}")
        pipeline_only = source is None and source_prefix is None
        s          = storage.query_stats(
            con, cutoff, source=source, source_prefix=source_prefix,
            default_pipeline_only=pipeline_only, language=language,
        )
        worst      = storage.query_worst_items(
            con, cutoff, n, source=source, source_prefix=source_prefix,
            default_pipeline_only=pipeline_only, language=language,
        )
        most_missed = storage.query_most_missed_alltime(con, language=language)
        day_streak = streak_mod.get_streak(con)
        progress = _xp_progress(con)
        last_session = _last_session(con, source, source_prefix, pipeline_only, language)
    finally:
        con.close()

    _print_stats_block(s, days, header="📋 Practice report", day_streak=day_streak,
                       progress=progress, last_session=last_session)
    _print_worst_items(worst, days, n)
    _print_most_missed(most_missed)


@app.command("focus")
def focus(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    days: int = typer.Option(
        30,
        "--days",
        help="Look-back window in days for performance analysis.",
        show_default=True,
        min=1,
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        help=(
            "Exact source label to analyse (e.g. 'pipeline:teams_01').  "
            "Mutually exclusive with --source-prefix."
        ),
    ),
    source_prefix: Optional[str] = typer.Option(
        None,
        "--source-prefix",
        help=(
            "Source prefix filter (e.g. 'pipeline:').  "
            "Mutually exclusive with --source."
        ),
    ),
    seed: Optional[int] = typer.Option(
        None,
        "--seed",
        help="Integer seed passed through to the practice session.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print chosen mode and metrics without running a practice session.",
        is_flag=True,
    ),
) -> None:
    """Analyse recent performance and run a targeted practice session."""
    _validate_source_opts(source, source_prefix)

    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)

    cutoff = _cutoff_iso(days)

    con = storage.connect(db)
    try:
        source, source_prefix = _auto_resolve_source(con, source, source_prefix)
        pipeline_only = source is None and source_prefix is None
        metrics = storage.query_focus_metrics(
            con, cutoff,
            source=source,
            source_prefix=source_prefix,
            default_pipeline_only=pipeline_only,
        )
    finally:
        con.close()

    mode, n, rationale = _choose_focus_mode(metrics)
    # When auto-resolve fell back to a prefix (source is None), build a
    # human-readable display label so _print_focus_summary never shows "None".
    source_display = (
        source if source is not None
        else (f"{source_prefix}*" if source_prefix else "(all sources)")
    )
    _print_focus_summary(metrics, days, source_display, mode, n, rationale)

    if dry_run:
        return

    practice(
        db=db,
        n=n,
        source=source,
        source_prefix=None,
        seed=seed,
        mode=mode,
        extra=True,
    )


# ---------------------------------------------------------------------------
# Example-generation helpers (used by generate-examples command)
# ---------------------------------------------------------------------------

def _accusative_np(np: str) -> str:
    """Convert a nominative noun phrase to accusative form.

    Only masculine nouns change: ``der …`` → ``den …``.
    Feminine (``die``) and neuter (``das``) are identical in accusative, so
    they are returned unchanged.  This produces grammatically correct German
    for "Ich sehe …" templates across all three genders.
    """
    if np.lower().startswith("der "):
        return "den " + np[4:]
    return np


def _classify_item(item: dict) -> str:
    """Return a broad word-type tag used by :func:`_generate_example_sentences`.

    Tags (in priority order, explicit notes signals before heuristics):

    ``"noun"``
        ``notes`` contains ``"substantiv"`` (primary, reliable).  Fallback:
        :func:`drills._is_noun` article-prefix heuristic, only after all
        explicit notes signals have been checked (prevents verb phrases like
        ``"Die Liste abhaken"`` from being misclassified as nouns).

    ``"reflexive_verb"``
        ``notes`` contains ``"reflexiv"`` (case-insensitive) **or** ``de``
        starts with ``"sich "`` (case-insensitive).  Checked before
        ``"verb"`` because reflexive verbs also carry the ``"Verb"`` tag.

    ``"adverb"``
        Leading notes token contains ``"adverb"``.  Checked **before**
        ``"verb"`` because ``"adverb"`` is a super-string of ``"verb"``.

    ``"verb"``
        Leading notes token contains ``"verb"`` (catches ``"Verb"``,
        ``"Verbphrase"``, ``"Reflexives Verb"`` etc.).  Also triggered as a
        heuristic when ``de`` starts with a lower-case character and
        contains a space (typical for stored infinitives like
        ``"laufen"`` written without capitalisation).

    ``"adjective"``
        Leading notes token contains ``"adjektiv"`` or ``"adjective"``.

    ``"phrase"``
        ``notes`` contains any of ``"phrase"``, ``"ausdruck"``,
        ``"idiom"`` (case-insensitive).

    ``"other"``
        Fallback when no signal matches.
    """
    notes_lc = (item.get("notes") or "").lower()
    de       = (item.get("de")    or "").strip()
    tok      = drills._notes_type_token(item)  # first word of notes, lower-cased

    # ── Explicit notes signals (checked first, most reliable) ─────────────
    # "Substantiv" is the definitive noun tag from the pipeline importer.
    if "substantiv" in notes_lc:
        return "noun"

    # Reflexive before plain verb (notes may say "Reflexives Verb" or similar)
    if "reflexiv" in notes_lc or de.lower().startswith("sich "):
        return "reflexive_verb"

    # Adverb before verb: "adverb" is a super-string of "verb"
    if "adverb" in tok:
        return "adverb"

    if "verb" in tok:
        return "verb"

    if "adjektiv" in tok or "adjective" in tok:
        return "adjective"

    # Phrase / expression / idiom — catches "Ausdruck", "Idiomatischer Ausdruck"
    if any(w in notes_lc for w in ("phrase", "ausdruck", "idiom")):
        return "phrase"

    # ── Fallback heuristics (less reliable than explicit notes) ────────────
    # Article-prefix heuristic: "Die Liste abhaken" starts with "die" but is
    # actually a verb phrase — only apply this when no notes signal fired above.
    if drills._is_noun(item):
        return "noun"

    # Lowercase-initial + space → probable infinitive / verb phrase
    if de and de[0].islower() and " " in de:
        return "verb"

    return "other"


def _generate_example_sentences(item: dict, max_k: int = 2) -> list[str]:
    """Return up to *max_k* template-based German example sentences for *item*.

    Returns an **empty list** when the item is already sentence-like (passes
    :func:`drills._is_sentence_eligible`) — those items don't need synthetic
    context.  Also returns ``[]`` when ``de`` is blank.

    Template rules per word type
    ----------------------------
    **noun** — uses ``de_mit_artikel`` (nominative); accusative form for
    "Ich sehe …" (``der → den``; feminine/neuter unchanged):

    1. ``"Das ist {de_mit_artikel}."``
    2. ``"Ich sehe {acc}."``

    **reflexive_verb** — strips leading ``"sich "`` and injects ``"mich"``:

    1. ``"Ich möchte mich {rest}."``
    2. ``"Ich werde mich {rest}."``

    **verb** — uses ``de`` (infinitive) directly:

    1. ``"Ich möchte {de}."``
    2. ``"Ich kann {de}."``

    **adjective**:

    1. ``"Das ist {de}."``
    2. ``"Heute bin ich {de}."``

    **adverb** (1 sentence only — further templates risk bad grammar):

    1. ``"Er sagt es {de}."``

    **phrase / expression / idiom**:

    1. ``"Ich versuche, {de}."``
    2. ``"Manchmal muss man einfach {de}."``

    **other / fallback** (1 sentence only):

    1. ``"Das bedeutet: {de}."``
    """
    # ── Sentence gate: skip items that are already sentence-like ──────────
    if drills._is_sentence_eligible(item):
        return []

    de     = (item.get("de")             or "").strip()
    de_mit = (item.get("de_mit_artikel") or de).strip()

    if not de:
        return []

    word_type = _classify_item(item)

    if word_type == "noun":
        acc = _accusative_np(de_mit)
        candidates = [
            f"Das ist {de_mit}.",
            f"Ich sehe {acc}.",
        ]

    elif word_type == "reflexive_verb":
        if de.lower().startswith("sich "):
            rest = de[5:].strip()   # e.g. "verabschieden"
        else:
            rest = de
        candidates = [
            f"Ich möchte mich {rest}.",
            f"Ich werde mich {rest}.",
        ]

    elif word_type == "verb":
        candidates = [
            f"Ich möchte {de}.",
            f"Ich kann {de}.",
        ]

    elif word_type == "adjective":
        candidates = [
            f"Das ist {de}.",
            f"Heute bin ich {de}.",
        ]

    elif word_type == "adverb":
        candidates = [f"Er sagt es {de}."]    # one template only for adverbs

    elif word_type == "phrase":
        candidates = [
            f"Ich versuche, {de}.",
            f"Manchmal muss man einfach {de}.",
        ]

    else:   # "other" / unknown
        candidates = [f"Das bedeutet: {de}."]

    return candidates[:max_k]


@app.command("generate-examples")
def generate_examples(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    max_per_item: int = typer.Option(
        2,
        "--max-per-item",
        help="Maximum number of example sentences to generate per vocab item.",
        show_default=True,
        min=1,
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="Process at most this many vocab items (useful for testing).",
        min=1,
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        help=(
            "Exact source label to filter (e.g. 'pipeline:teams_01').  "
            "Mutually exclusive with --source-prefix."
        ),
    ),
    source_prefix: Optional[str] = typer.Option(
        None,
        "--source-prefix",
        help=(
            "Source prefix filter (e.g. 'pipeline:').  "
            "Mutually exclusive with --source."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print what would be generated without writing to the DB.",
    ),
) -> None:
    """Generate template-based example sentences for vocab items that lack them.

    Only items that are *not* already sentence-like (i.e. they would not
    pass the cloze eligibility gate) are considered.  For each eligible item
    up to ``--max-per-item`` sentences are generated from language-specific
    templates (nouns, verbs, adjectives, adverbs, phrases).

    Re-running is safe: sentences already stored in ``examples`` are skipped
    so no duplicates are created.
    """
    _validate_source_opts(source, source_prefix)

    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)

    con = storage.connect(db)
    try:
        source, source_prefix = _auto_resolve_source(con, source, source_prefix)
        pipeline_only = source is None and source_prefix is None

        items = storage.fetch_vocab_items_all(
            con,
            source=source, source_prefix=source_prefix,
            default_pipeline_only=pipeline_only,
            limit=limit,
        )
    except Exception:
        con.close()
        raise

    if dry_run:
        typer.echo(
            f"\n🔍 Dry-run (no DB writes)"
            f"  — up to {max_per_item} example(s) per item\n"
            f"{'─' * 60}"
        )

    n_sentence_items = 0  # skipped — already sentence-like
    n_empty_items    = 0  # skipped — no de content
    n_processed      = 0  # items that had at least one template
    n_inserted       = 0  # sentences actually written (real run)
    n_already_exist  = 0  # sentences skipped because already in DB

    try:
        for item in items:
            sentences = _generate_example_sentences(item, max_per_item)

            if not sentences:
                # Distinguish "already a sentence" from "no content"
                de = (item.get("de") or "").strip()
                if de and drills._is_sentence_eligible(item):
                    n_sentence_items += 1
                else:
                    n_empty_items += 1
                continue

            n_processed += 1

            # Fetch already-stored sentences to detect duplicates
            existing: set[str] = storage.fetch_existing_example_sentences(
                con, item["id"]
            )

            if dry_run:
                de_display = _trunc(item.get("de") or "", 35)
                wt         = _classify_item(item)
                typer.echo(f"[ID {item['id']:>3} | {wt:<14}]  {de_display}")
                for sent in sentences:
                    marker = "  (already stored)" if sent in existing else ""
                    typer.echo(f"    → {sent}{marker}")
            else:
                for sent in sentences:
                    if sent in existing:
                        n_already_exist += 1
                        continue
                    storage.insert_example(
                        con,
                        vocab_id=item["id"],
                        de_sentence=sent,
                        difficulty=2,
                        style_tag="template",
                    )
                    existing.add(sent)   # prevent in-loop self-duplicates
                    n_inserted += 1

        if not dry_run:
            con.commit()

    finally:
        con.close()

    # ── Summary ───────────────────────────────────────────────────────────
    if dry_run:
        typer.echo(f"{'─' * 60}")
        typer.echo(
            f"\n📋 Dry-run summary\n"
            f"   Items checked          : {len(items)}\n"
            f"   Items with templates   : {n_processed}\n"
            f"   Sentence-like skipped  : {n_sentence_items}\n"
            f"   Empty / skipped        : {n_empty_items}\n"
        )
    else:
        typer.echo(
            f"\n✅ generate-examples complete\n"
            f"   Items checked          : {len(items)}\n"
            f"   Items with templates   : {n_processed}\n"
            f"   Sentences inserted     : {n_inserted}\n"
            f"   Already existed        : {n_already_exist}\n"
            f"   Sentence-like skipped  : {n_sentence_items}\n"
        )


def _open_readonly(db: Path):
    """Read-only connection (dry runs must not migrate or write anything)."""
    import sqlite3
    return sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)


def _backup_db(db: Path, label: str) -> Path:
    """Copy *db* to ``<db dir>/backups/<stem>_<timestamp>_<label>.db`` (SQLite
    backup API, safe while the DB is open elsewhere) and return the path."""
    import sqlite3
    dest_dir = db.parent / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    dest = dest_dir / f"{db.stem}_{stamp}_{label}.db"
    src = sqlite3.connect(str(db))
    out = sqlite3.connect(str(dest))
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    return dest


def _print_proposals(items: list[dict], result) -> None:
    """Print an enrich.BatchResult next to the items it is about."""
    by_id = {p.vocab_id: p for p in result.proposals}
    for it in items:
        head = f"[ID {it['id']:>3}] {_trunc(it.get('de_mit_artikel') or it.get('de'), 45)}  —  {_trunc(it.get('en'), 35)}"
        typer.echo(head)
        p = by_id.get(it["id"])
        if p is None:
            typer.echo(f"    ✗ rejected: {result.rejected.get(it['id'], 'no proposal')}")
            continue
        old_wt = it.get("word_type") or "—"
        plural = f"   plural: {p.plural}" if p.plural else ""
        typer.echo(f"    word_type: {old_wt} → {p.word_type}{plural}")
        if p.article_form:
            typer.echo(f"    with article: {p.article_form}")
        if p.en and p.en != it.get("en"):
            typer.echo(f"    en: {p.en}")
        if p.af:
            typer.echo(f"    af: {p.af}")
        if p.notes:
            typer.echo(f"    notes: {p.notes}")
        for ex in p.examples:
            marked = ex.de.replace(ex.cloze, f"[{ex.cloze}]", 1) if ex.cloze in ex.de else ex.de
            typer.echo(f"    + {marked}")
            if ex.en:
                typer.echo(f"      ({ex.en})")
        for d in p.dropped:
            typer.echo(f"    - dropped example {d}")


@app.command("enrich-vocab")
def enrich_vocab(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite database file.",
                            show_default=True),
    dry_run: bool = typer.Option(
        False, "--dry-run",
        help="Count pending items and estimate the cost. No API calls, read-only."),
    preview: Optional[int] = typer.Option(
        None, "--preview", min=1,
        help="Ask the model about the first N pending items and print the proposed "
             "changes. Costs a little API credit; read-only, nothing is written."),
    limit: Optional[int] = typer.Option(
        None, "--limit", min=1, help="Process at most this many pending items."),
    batch_size: int = typer.Option(
        20, "--batch-size", min=1, max=50, help="Items per API request.", show_default=True),
    price_in: Optional[float] = typer.Option(
        None, "--price-in", help="USD per 1M input tokens (default: known price for the model)."),
    price_out: Optional[float] = typer.Option(
        None, "--price-out", help="USD per 1M output tokens (default: known price for the model)."),
    no_backup: bool = typer.Option(
        False, "--no-backup", help="Skip the automatic DB backup before writing."),
    language: Optional[str] = typer.Option(
        None, "--language", help="Only this language's items, e.g. 'fr' (default: every language)."),
    afrikaans: bool = typer.Option(
        False, "--afrikaans",
        help="Also ask for the Afrikaans translation of non-German items (off by default; "
             "German items get it when imported)."),
) -> None:
    """Fill word_type, plural (nouns) and example sentences for existing vocab (#39).

    Items are sent in batches of one language each, with that language's
    prompt (#105).  French items also get their article form, English and
    notes (gender, feminine of adjectives, remarks) where those are empty.

    Batched and resumable: each batch is committed on its own and an item is
    done once it has been enriched, so re-running continues where it
    stopped.  Existing word_type / plural values are never overwritten.
    Start with --dry-run, then --preview 10, then a real run.
    """
    from german_pipeline import enrich, llm

    if dry_run and preview:
        typer.echo("❌ --dry-run and --preview are mutually exclusive.", err=True)
        raise typer.Exit(code=1)
    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)
    if language is not None:
        _check_language(language)

    def _cost_line(est: dict) -> str:
        if est["cost_usd"] is None:
            return ("   Estimated cost     : unknown price for this model — "
                    "pass --price-in / --price-out (USD per 1M tokens)")
        return (f"   Estimated cost     : ~${est['cost_usd']:.4f}  "
                f"(at ${est['price_in']}/1M in, ${est['price_out']}/1M out; check current pricing)")

    # ── Dry run / preview: read-only connection ───────────────────────────
    if dry_run or preview:
        con = _open_readonly(db)
        try:
            items = enrich.pending_items(con, limit=limit, language=language)
        finally:
            con.close()
        est = enrich.estimate(items, batch_size, price_in=price_in, price_out=price_out)
        if dry_run:
            typer.echo(
                f"\n🔍 enrich-vocab dry run (no API calls, nothing written)\n"
                f"   Pending items      : {est['items']}\n"
                f"   Batches            : {est['batches']} × up to {batch_size}\n"
                f"   Model              : {est['model']}\n"
                f"   Estimated tokens   : ~{est['input_tokens']:,} in, ~{est['output_tokens']:,} out\n"
                + _cost_line(est) + "\n"
            )
            return

        sample = items[:preview]
        if not sample:
            typer.echo("Nothing pending — every item is already enriched.")
            return
        typer.echo(f"\n🔎 Preview of {len(sample)} item(s) — nothing is written\n{'─' * 70}")
        total_in = total_out = 0
        for group in enrich.batches(sample, batch_size):
            try:
                result = enrich.request_batch(
                    group, afrikaans=afrikaans and group[0].get("language", "de") != "de")
            except llm.LLMError as exc:
                typer.echo(f"❌ {exc}", err=True)
                raise typer.Exit(code=1)
            total_in += result.input_tokens
            total_out += result.output_tokens
            _print_proposals(group, result)
        typer.echo("─" * 70)
        actual = enrich.cost_usd(total_in, total_out, price_in=price_in, price_out=price_out)
        typer.echo(f"   Preview used       : {total_in:,} in / {total_out:,} out tokens"
                   + (f" (~${actual:.4f})" if actual is not None else ""))
        if est["items"] and total_in:
            scale = est["items"] / len(sample)
            full = enrich.cost_usd(int(total_in * scale), int(total_out * scale),
                                   price_in=price_in, price_out=price_out)
            if full is not None:
                typer.echo(f"   All {est['items']} pending   : ~${full:.4f} at this rate")
        return

    # ── Real run ──────────────────────────────────────────────────────────
    if not no_backup:
        backup = _backup_db(db, "before-enrich")
        typer.echo(f"💾 Backup: {backup}")

    con = storage.connect(db)
    try:
        storage.init_db(con)   # schema v2 columns (plural, enriched_at, examples.cloze)
        items = enrich.pending_items(con, limit=limit, language=language)
        if not items:
            typer.echo("Nothing pending — every item is already enriched.")
            return
        est = enrich.estimate(items, batch_size, price_in=price_in, price_out=price_out)
        typer.echo(f"✏️  Enriching {len(items)} item(s) in {est['batches']} batch(es) "
                   f"with {est['model']}…")
        typer.echo(_cost_line(est))

        def _progress(i: int, total: int, result) -> None:
            typer.echo(f"   batch {i}/{total}: {len(result.proposals)} item(s) written"
                       + (f", {len(result.rejected)} left pending" if result.rejected else ""))

        summary = enrich.run(con, items, batch_size=batch_size, on_batch=_progress,
                             afrikaans=afrikaans)
    finally:
        con.close()

    spent = enrich.cost_usd(summary.input_tokens, summary.output_tokens,
                            price_in=price_in, price_out=price_out)
    typer.echo(
        f"\n✅ enrich-vocab {'stopped' if summary.stopped else 'complete'}\n"
        f"   Items enriched     : {summary.items_written}\n"
        f"   Examples added     : {summary.examples_written}\n"
        f"   Left pending       : {len(summary.rejected)} rejected, "
        f"{len(summary.failed_batches)} failed batch(es) — re-run to retry\n"
        f"   Tokens used        : {summary.input_tokens:,} in / {summary.output_tokens:,} out"
        + (f" (~${spent:.4f})" if spent is not None else "")
    )
    for f in summary.failed_batches:
        typer.echo(f"   ⚠️  {f}")
    if summary.stopped:
        typer.echo(f"❌ Stopped: {summary.stopped}", err=True)
        raise typer.Exit(code=1)


def _notes_short(notes: Optional[str], max_len: int = 60) -> str:
    """Return a truncated version of *notes* for Anki card backs.

    Keeps up to *max_len* characters, appending '…' when cut.  Returns an
    empty string if *notes* is ``None`` or blank.
    """
    if not notes:
        return ""
    return notes if len(notes) <= max_len else notes[: max_len - 1] + "…"


@app.command("export-pack")
def export_pack(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    days: int = typer.Option(
        30,
        "--days",
        help="Look-back window in days for the worst-items query.",
        show_default=True,
        min=1,
    ),
    worst_n: int = typer.Option(
        30,
        "--worst-n",
        help="Number of worst-performing items (window) to include.",
        show_default=True,
        min=0,
    ),
    missed_n: int = typer.Option(
        20,
        "--missed-n",
        help="Number of most-missed items (all-time) to include.",
        show_default=True,
        min=0,
    ),
    min_attempts: int = typer.Option(
        3,
        "--min-attempts",
        help=(
            "Minimum window attempts required for an item to appear in the "
            "worst-items list.  Use 0 to include never-practised items."
        ),
        show_default=True,
        min=0,
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        help=(
            "Exact source label to filter (e.g. 'pipeline:teams_01').  "
            "Mutually exclusive with --source-prefix."
        ),
    ),
    source_prefix: Optional[str] = typer.Option(
        None,
        "--source-prefix",
        help=(
            "Source prefix filter (e.g. 'pipeline:').  "
            "Mutually exclusive with --source."
        ),
    ),
    alltime_scope: AllTimeScope = typer.Option(
        AllTimeScope.filtered,
        "--alltime-scope",
        help=(
            "Scope for the most-missed all-time query.  "
            "'filtered' (default): apply the same source filter as worst-items.  "
            "'global': no source filter — truly all-time across every source."
        ),
        show_default=True,
    ),
    out_dir: Path = typer.Option(
        Path("output"),
        "--out-dir",
        help="Directory to write the exported files into.",
        show_default=True,
    ),
    language: str = typer.Option(
        "de",
        "--language",
        help="Language of the items, e.g. 'de' or 'fr' (issue #131).",
        show_default=True,
    ),
) -> None:
    """Export worst + most-missed items as a timestamped Anki TSV and full CSV.

    Two files are written to ``--out-dir``:

    \b
    1. ``study_pack_YYYY-MM-DD_HH-MM.tsv``  — two-column Anki import file
       Front: German word (de_mit_artikel or de)
       Back : English meaning — brief notes hint
    2. ``study_pack_YYYY-MM-DD_HH-MM.csv``  — full details with all metric
       columns (id, de, de_mit_artikel, en, af, notes, source, pack_source,
       window accuracy/attempts/near-misses, all-time miss_count/accuracy).

    Pack composition (union by vocab_id, no duplicates):
      • Worst N items  — lowest window accuracy, ≥ ``--min-attempts`` attempts
      • Most-missed N  — highest all-time miss count, ≥ ``--min-attempts`` total
    """
    _validate_source_opts(source, source_prefix)
    _check_language(language)

    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)

    cutoff = _cutoff_iso(days)

    con = storage.connect(db)
    try:
        source, source_prefix = _auto_resolve_source(con, source, source_prefix, language)
        if language != "de":
            typer.echo(f"Language: {languages_mod.get(language).name}")
        pipeline_only = source is None and source_prefix is None

        # ── Worst items: window, source-filtered ──────────────────────────
        worst = storage.query_worst_items(
            con, cutoff, worst_n,
            source=source, source_prefix=source_prefix,
            default_pipeline_only=pipeline_only,
            min_attempts=min_attempts,
            language=language,
        )

        # ── Most-missed: all-time, scope-dependent ────────────────────────
        if alltime_scope == AllTimeScope.global_:
            missed = storage.query_most_missed_alltime(
                con, top_n=missed_n,
                min_attempts=min_attempts,
                language=language,
                # no source filter — global scope (the language still applies)
            )
        else:   # filtered
            missed = storage.query_most_missed_alltime(
                con, top_n=missed_n,
                min_attempts=min_attempts,
                source=source, source_prefix=source_prefix,
                default_pipeline_only=pipeline_only,
                language=language,
            )

        # ── Union by vocab_id ─────────────────────────────────────────────
        worst_ids  = {row["id"] for row in worst}
        missed_ids = {row["id"] for row in missed}
        all_ids    = list(worst_ids | missed_ids)

        if not all_ids:
            typer.echo(
                "⚠️  No items found matching the given filters and thresholds — "
                "nothing to export.\n"
                "   Tip: lower --min-attempts or widen the source filter.",
            )
            raise typer.Exit(code=0)

        # ── Fetch full vocab fields ───────────────────────────────────────
        vocab_rows = storage.fetch_vocab_by_ids(con, all_ids)

    finally:
        con.close()

    # ── Build lookup tables ───────────────────────────────────────────────
    worst_by_id  = {r["id"]: r for r in worst}
    missed_by_id = {r["id"]: r for r in missed}
    vocab_by_id  = {r["id"]: r for r in vocab_rows}

    # ── Stable output order: worst (in rank order) then missed-only ───────
    worst_ordered = [r["id"] for r in worst]
    missed_only   = [r["id"] for r in missed if r["id"] not in worst_ids]
    ordered_ids   = worst_ordered + missed_only

    def _pack_membership(vid: int) -> str:
        in_w = vid in worst_ids
        in_m = vid in missed_ids
        if in_w and in_m:
            return "both"
        return "worst" if in_w else "missed"

    # ── Prepare output directory + timestamped filenames ─────────────────
    ts_str   = datetime.now().strftime("%Y-%m-%d_%H-%M")
    out_dir.mkdir(parents=True, exist_ok=True)
    tsv_path = out_dir / f"study_pack_{ts_str}.tsv"
    csv_path = out_dir / f"study_pack_{ts_str}.csv"

    # ── Write Anki TSV (2-col, no header — Anki import format) ───────────
    tsv_count = 0
    with tsv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter="\t")
        for vid in ordered_ids:
            v = vocab_by_id.get(vid)
            if not v:
                continue
            front = (v.get("de_mit_artikel") or v.get("de") or "").strip()
            en    = (v.get("en") or "").strip()
            ns    = _notes_short(v.get("notes"))
            back  = f"{en} — {ns}" if ns else en
            writer.writerow([front, back])
            tsv_count += 1

    # ── Write full CSV (with all metric columns) ──────────────────────────
    _CSV_FIELDS = [
        "id", "de", "de_mit_artikel", "en", "af", "notes", "source",
        "pack_source",
        # window metrics (from worst_items; blank for missed-only items)
        "acc_window", "attempts_window", "near_miss_window", "last_seen",
        # all-time metrics (from most_missed; blank for worst-only items)
        "miss_count", "total_attempts", "acc_alltime",
    ]
    csv_count = 0
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_FIELDS)
        writer.writeheader()
        for vid in ordered_ids:
            v = vocab_by_id.get(vid)
            if not v:
                continue
            w = worst_by_id.get(vid, {})
            m = missed_by_id.get(vid, {})
            writer.writerow({
                "id":               vid,
                "de":               v.get("de") or "",
                "de_mit_artikel":   v.get("de_mit_artikel") or "",
                "en":               v.get("en") or "",
                "af":               v.get("af") or "",
                "notes":            v.get("notes") or "",
                "source":           v.get("source") or "",
                "pack_source":      _pack_membership(vid),
                # window metrics — present only for items in worst list
                "acc_window":       f"{w['acc_window']:.4f}" if "acc_window" in w else "",
                "attempts_window":  w.get("attempts_window", ""),
                "near_miss_window": w.get("near_miss_window", ""),
                "last_seen":        w.get("last_seen") or "",
                # all-time metrics — present only for items in missed list
                "miss_count":       m.get("miss_count", ""),
                "total_attempts":   m.get("total_attempts", ""),
                "acc_alltime":      f"{m['acc_alltime']:.4f}" if "acc_alltime" in m else "",
            })
            csv_count += 1

    # ── Summary ───────────────────────────────────────────────────────────
    both_count = len(worst_ids & missed_ids)
    source_display = (
        source if source is not None
        else (f"{source_prefix}*" if source_prefix else "(all sources)")
    )
    typer.echo(
        f"\n📦 Study pack exported\n"
        f"   Source filter : {source_display}\n"
        f"   Window        : last {days} days, ≥{min_attempts} attempts\n"
        f"   Alltime scope : {alltime_scope.value}\n"
        f"   {'─' * 38}\n"
        f"   Worst items   : {len(worst_ids)}\n"
        f"   Most-missed   : {len(missed_ids)}\n"
        f"   In both       : {both_count}\n"
        f"   Total exported: {csv_count}\n"
        f"\n"
        f"   Anki TSV  → {tsv_path}\n"
        f"   Full CSV  → {csv_path}\n"
    )


@app.command("plan")
def plan_cmd(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite database file.",
                            show_default=True),
    source: Optional[str] = typer.Option(None, "--source", help="Exact source, e.g. 'word_trees'."),
    source_prefix: Optional[str] = typer.Option(None, "--source-prefix",
                                                help="Source prefix, e.g. 'pipeline:'."),
    language: str = typer.Option(languages_mod.DEFAULT, "--language",
                                 help="Language of the plan, e.g. 'de' or 'fr'."),
) -> None:
    """Show today's plan without practising: done, left and the next days.

    Same plan as ``practice``, the Practice page and ``GET /queue``.  Each
    language has its own plan, daily goal and new-word cap.
    """
    if source and source_prefix:
        typer.echo("❌ --source and --source-prefix are mutually exclusive.", err=True)
        raise typer.Exit(code=1)
    _check_language(language)
    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)
    con = storage.connect(db)
    try:
        storage.init_db(con)
        plan = daily_plan.today_plan(con, source=source, source_prefix=source_prefix,
                                     language=language)
    finally:
        con.close()

    label = _plan_label(source, source_prefix)
    if language != languages_mod.DEFAULT:
        label = f"{languages_mod.get(language).name} · {label}"
    typer.echo(f"{label[0].upper() + label[1:]} · {plan.today:%a %d %b %Y}")
    typer.echo(f"  Reviews:   {plan.reviews_done} done · {plan.reviews_left} left "
               f"(daily goal {plan.goal})")
    typer.echo(f"  New words: {plan.new_done} done · {plan.new_left} left "
               f"(up to {plan.new_cap} today)")
    if plan.welcome_back and plan.warm_up_ids:
        typer.echo(f"  Welcome back: today starts with {len(plan.warm_up_ids)} words you "
                   "know well, and no new words.")
    if plan.done_for_today:
        typer.echo("  🎉 Done for today. Anything more is a bonus (`practice --extra`).")
    else:
        typer.echo(f"  {plan.remaining} to go: `python cli.py practice`")
    if plan.waiting:
        typer.echo(f"  Ready beyond today: {plan.waiting}, spread over the next days.")
    upcoming = [(d, n) for d, n in plan.forecast if d > plan.today]
    if upcoming:
        typer.echo("  Next days: " + " · ".join(f"{d:%a} {n}" for d, n in upcoming))


@app.command("goal")
def goal_cmd(
    new_goal: Optional[int] = typer.Argument(
        None, help=f"Set the daily goal ({daily_plan.GOAL_RANGE[0]}–{daily_plan.GOAL_RANGE[1]}).",
    ),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite database file.",
                            show_default=True),
    language: str = typer.Option(languages_mod.DEFAULT, "--language",
                                 help="Language whose goal to show or set, e.g. 'de' or 'fr'."),
    new_per_day: Optional[int] = typer.Option(
        None, "--new-per-day",
        help=f"Also set the language's new-word cap ({daily_plan.NEW_PER_DAY_RANGE[0]}–"
             f"{daily_plan.NEW_PER_DAY_RANGE[1]}).",
    ),
) -> None:
    """Show today's goal, the streak and streak freezes; or set the daily goal.

    The goal is the daily review goal of today's plan (also set under
    "Daily goal" on the Practice page).  Each language has its own goal and
    new-word cap (``--language``); the streak and XP are shared.  Meeting a
    goal 3 days in a row (in any language) earns a streak freeze (up to 2);
    a day without practice uses one automatically.
    """
    _check_language(language)
    if not db.exists():
        typer.echo(f"❌ DB not found: {db}  (run `python cli.py init` first)", err=True)
        raise typer.Exit(code=1)
    con = storage.connect(db)
    try:
        storage.init_db(con)
        name = "" if language == languages_mod.DEFAULT else f" ({languages_mod.get(language).name})"
        if new_goal is not None or new_per_day is not None:
            s = daily_plan.set_settings(con, goal=new_goal, new_per_day=new_per_day,
                                        language=language)
            if new_goal is not None:
                typer.echo(f"✅ Daily goal{name} set to {s.goal}.")
            if new_per_day is not None:
                typer.echo(f"✅ New words per day{name} set to {s.new_per_day}.")
        g = goals_mod.status(con, language=language)
        st = streak_mod.get_streak(con)
    finally:
        con.close()
    typer.echo(_goal_line(g, st))
    typer.echo(f"🔥 {streak_mod.message(st)}")
    if st.goal_run:
        typer.echo(f"   Goal met {st.goal_run} day{'s' if st.goal_run != 1 else ''} in a row.")


@app.command("daily")
def daily(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    seed: Optional[int] = typer.Option(
        None,
        "--seed",
        help="Integer seed for reproducible item ordering.",
    ),
) -> None:
    """15-question mixed practice session using the latest pipeline source."""
    practice(db=db, n=15, source=None, source_prefix=None, seed=seed, mode=PracticeMode.mixed, extra=True)


@app.command("drill-articles")
def drill_articles(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    seed: Optional[int] = typer.Option(
        None,
        "--seed",
        help="Integer seed for reproducible item ordering.",
    ),
) -> None:
    """15-question article-recall drill using the latest pipeline source."""
    practice(db=db, n=15, source=None, source_prefix=None, seed=seed, mode=PracticeMode.articles, extra=True)


@app.command("drill-cloze")
def drill_cloze(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    seed: Optional[int] = typer.Option(
        None,
        "--seed",
        help="Integer seed for reproducible item ordering.",
    ),
) -> None:
    """10-question cloze (fill-in-the-blank) drill using the latest pipeline source."""
    practice(db=db, n=10, source=None, source_prefix=None, seed=seed, mode=PracticeMode.cloze, extra=True)


@app.command("drill-mcq")
def drill_mcq(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
    seed: Optional[int] = typer.Option(
        None,
        "--seed",
        help="Integer seed for reproducible item ordering.",
    ),
) -> None:
    """10-question multiple-choice drill using the latest pipeline source."""
    practice(db=db, n=10, source=None, source_prefix=None, seed=seed, mode=PracticeMode.mcq, extra=True)


@app.command("weekly-report")
def weekly_report(
    db: Path = typer.Option(
        _DEFAULT_DB,
        "--db",
        help="Path to the SQLite database file.",
        show_default=True,
    ),
) -> None:
    """7-day practice report with top 20 worst items using the latest pipeline source."""
    report(db=db, days=7, n=20, source=None, source_prefix=None)


if __name__ == "__main__":
    app()
