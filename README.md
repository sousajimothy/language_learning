# 🇩🇪 German Language Learning

A personal Streamlit app for building and drilling a German vocabulary database, backed by GPT enrichment and a local SQLite practice engine.

---

## Overview

Raw German words or phrases are pasted in, enriched by GPT (article, English translation, Afrikaans translation, word type / notes), and stored in a local SQLite database. From there, the app supports spaced-repetition-style drilling, performance analytics, targeted study-pack generation, and export to multiple formats.

---

## Pages

| # | Page | Purpose |
|---|------|---------|
| 🏠 | **Home** | Dashboard — live stats (words, attempts, accuracy), quick-start cards |
| 1 | **Vocab Export** | Paste raw words → GPT enrichment → preview cards → export or import to DB |
| 2 | **Import** | Upload a vocabulary file (XLSX / CSV / TSV) and import it into the practice DB |
| 3 | **Practice** | Interactive drill sessions — multiple-choice and typed-answer modes |
| 4 | **Stats** | Performance charts — accuracy over time, drill-type breakdown |
| 5 | **Report** | Worst-performing items report with Plotly charts |
| 6 | **Export Pack** | Generate a focused study pack (TSV / CSV) from weakest items |
| 7 | **AI Agent** | Chat with GPT about your vocabulary DB — find words by theme, surface weak spots |
| 8 | **Explainers** | Interactive grammar widgets (Konjunktiv II); the same pages and their exercises are in the phone app (`german_pipeline/explainers/`) |
| 9 | **Chat Import** | Paste a tutor chat (e.g. Teams) → clutter removed, each line sorted (word, phrase, correction, definition, homework, chit-chat…), duplicates flagged → review → enrich → save |

Optional `.env` entries for Chat Import: `CHAT_TUTOR_NAME` and `CHAT_MY_NAME` (display names as they appear in the chat) prefill the speaker fields.

See [docs/ROADMAP.md](docs/ROADMAP.md) for where this is heading (one phone-first app).

---

## Export Formats (Vocab Export page)

| Format | Use case |
|--------|----------|
| **TSV** | Anki import — two-column (Front / Back), headerless |
| **CSV** | Excel / Google Sheets / data tools — UTF-8 with BOM |
| **XLSX** | Full vocabulary table — all 5 fields, opens in Excel |
| **Markdown** | GFM pipe table — paste into Obsidian, a README, or any Markdown editor |
| **DOCX** | Formatted Word document — landscape A4, styled table, ready to share or print |
| **PDF** | Formatted PDF — landscape A4, styled table, ready to print or share |

---

## How it runs

The Raspberry Pi `pi5-homelab-01` is the home of the app and of the one database that receives answers ([docs/PI_HOSTING.md](docs/PI_HOSTING.md)):

| What | Where | How |
|---|---|---|
| Daily practice | Phone | The phone app from the Pi's API, over Tailscale |
| Admin: imports, stats, Practice, Chat Import, AI agent | Streamlit on the Pi | Open it in the PC's browser over Tailscale; it uses the same DB as the phone, so answers given on the phone show up in Stats |
| CLI (`plan`, `practice`, `stats`, imports) | In the Pi's admin container | `ssh -t pi5a "docker exec -it german-practice-admin-1 python cli.py plan"` |
| Development | PC | Code, tests, and running the apps against a *copy* of the DB; deploy with `scripts/deploy_pi.py` |

Since 2026-11-29 (issue #71) the PC no longer serves the app and never writes to the Pi's DB; its `output/german.db` is a read-only archive of the DB at the time of the move. Never open the Pi's `german.db` over a network share: SQLite needs local file locks. The rest of this README describes running everything locally for development.

---

## Setup

**Requirements:** [micromamba](https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html) and an OpenAI API key.

```bash
# Create and activate the environment
micromamba env create -f environment.yml
micromamba activate language_learning_env

# Add your API key
echo "OPENAI_API_KEY=sk-..." > .env

# Run the app
micromamba run -n language_learning_env streamlit run app.py
```

### OpenAI settings (`.env`)

All OpenAI calls go through `german_pipeline/llm.py`, which reads the model from `.env`. Nothing is hard-coded at call sites.

| Variable | Used for | Default |
|---|---|---|
| `OPENAI_API_KEY` | everything | required |
| `OPENAI_MODEL` | Vocab Export enrichment, Chat Import sorting | `gpt-6-luna` |
| `OPENAI_AGENT_MODEL` | AI Agent (tools + streaming) | `OPENAI_MODEL` |
| `OPENAI_FAST_MODEL` | tiny jobs (conversation titles, Reader word lookups) | `OPENAI_MODEL` |
| `OPENAI_TTS_MODEL` | word-tree audio (`cli.py word-tree-audio`) | `gpt-4o-mini-tts` |
| `OPENAI_TTS_VOICE` | voice for that audio | `marin` |

`gpt-4o-mini-tts` shuts down on 2027-01-06. OpenAI's replacement (`gpt-realtime-2.1-mini`) only works through the Realtime API, so after that date new word-tree audio needs a different TTS model or service. Audio that has already been generated keeps working.

`gpt-4o`, `gpt-4o-mini` and `gpt-4.1` shut down on 2027-01-14. OpenAI lists `gpt-6-luna` as their replacement. If a model rejects a parameter (e.g. `temperature` or `reasoning_effort`), the parameter is dropped and the request retried automatically. A bad key, a retired model, missing credit or no network each show a plain-English message.

Check that the key and model work:

```bash
micromamba run -n language_learning_env python cli.py llm-check
```

There's also a **Check OpenAI connection** button in the sidebar (under 🔌 OpenAI). If the model is the problem, the check lists the models your key can use.

The Streamlit pages show the daily streak, XP and level, the daily goal and streak freezes too, with the same numbers as the phone app and the CLI: **Home** has a "Streak & progress" row; **Practice** shows them before the session, the XP of each answer and a 🎯 goal counter during it (with "Daily goal reached!", a freeze earned or a level-up when they happen), and a summary at the end, including the accuracy vs. the last session; **Stats** has a "Streak & XP" section.

---

## Practice from the terminal (CLI)

`cli.py practice` follows the same daily plan as the Practice page and `GET /queue`: it asks the same items in the same order, and the answers count towards today's plan everywhere (Home, Practice, Stats, the API).

```bash
micromamba run -n language_learning_env python cli.py practice                     # today's plan
micromamba run -n language_learning_env python cli.py practice --n 5               # just the next 5 items of it
micromamba run -n language_learning_env python cli.py practice --source word_trees # today's plan for one source
micromamba run -n language_learning_env python cli.py practice --extra             # keep going: 10 extra items
```

- **Today's plan** (default): reviews up to the daily goal, most at-risk first, with new words mixed in (one after every two reviews) up to the daily cap. New words are marked `✨ new word`. Before the first question it prints the plan (`Today’s plan: 12 to review · 8 new.`); after a break of 4+ days it starts with a short warm-up of words you know well and no new words. At the end it says `Done for today.` or how many items are left in today's plan.
- When today's plan is done, `practice` says so and stops; `--extra` keeps going.
- `--source` / `--source-prefix` narrow today's plan to one source (default: all sources), as `GET /queue` does. `--n` stops after N items (default: the rest of today's plan). `--mode` picks the preferred drill types; a planned item that fits none of them gets another drill type, so nothing in the plan is skipped. `--seed` makes the drills reproducible (same drills as `GET /queue?seed=…`).
- `--extra` is optional practice beyond today's plan (the previous behaviour): ready and weak items, `--n` questions (default 10), from the latest pipeline source unless `--source` / `--source-prefix` is given. `quick`, `drill-articles`, `drill-cloze`, `drill-mcq` and `focus` run such extra sessions.
- The daily goal and new-word cap are set under "Daily goal" on the Practice page.
- **Daily streak**: every `practice` run (and the drill shortcuts) starts and ends with a streak line, e.g. `🔥 3 days in a row — today’s practice makes it 4.` `stats` and `report` show `Day streak`. A practice day is a local day (the app's time zone, `LL_TZ` on the Pi) with at least one answer from any page, the phone or the CLI. After a break it says `Welcome back — day 1 of a new streak` and keeps your longest streak; it never talks about a lost streak (`german_pipeline/streak.py`).
- **XP and levels**: every answer earns XP once, when it is saved: 10 for a correct answer, 5 for a near miss, 0 for anything else (XP never goes down), times a bonus for harder drills (`cloze` 1.5×, `article` 1.2×, the rest 1×). The session summary shows `XP earned`, `Total XP` with your level and `XP to next lvl`, and `🎉 Level up!` when you cross a level (levels start at 0, 500, 1 500, 3 000, 6 000 XP, then every 5 000). `stats` and `report` show `Total XP`. Rules in `german_pipeline/xp.py`; answers given before XP existed were counted once by the schema migration.
- **Daily goal and streak freezes**: the goal is the daily review goal of today's plan (`daily_review_goal`, set under "Daily goal" on the Practice page or with `python cli.py goal 25`): that many items answered today, or the whole plan when it is smaller. `practice` starts with `🎯 Daily goal: 12/20 today · 🧊 …`, prints `🎯 Daily goal reached!` when an answer meets it, and the summary shows `Daily goal`. Meeting the goal 3 days in a row earns a streak freeze (up to 2); a day without practice uses one automatically, so the streak survives ("A streak freeze kept your 5 days safe"). `python cli.py goal` shows the goal, the streak and the freezes; `stats` and `report` show `Streak freezes`. Days that met the goal are stored in the `goal_days` table (`german_pipeline/goals.py`); the freeze rules are in `german_pipeline/streak.py`.
- **Accuracy vs. the last session**: the session summary shows `vs. last sess  : ▲ +12%  (was 68%)` (or `→ same as last`, `▼ -8%  (was 85%)`, `(no prior session)`), compared with the most recent earlier session that had at least 3 answers, within the same source filter; a session with fewer than 3 answers is not compared. `stats` and `report` show `Last session`. `stats`, `report` and `export-pack` take `--language fr` for French items (default German; see [docs/LANGUAGES.md](docs/LANGUAGES.md)). Every answer stores its session (`attempts.session_id`, `german_pipeline/sessions.py`); answers from before were grouped into sessions by 30-minute gaps.
- Use `--db PATH` for another database.

---

## Practice API (FastAPI)

A small local API over the same practice engine as the Practice page: it picks items with the shared review schedule and saves answers to the same DB, so Streamlit, the CLI and the API all see the same progress.

```bash
micromamba run -n language_learning_env uvicorn german_pipeline.api:app --port 8000
```

Run it from the repo root (the DB is `output/german.db` there) or point it at another DB with `GERMAN_PIPELINE_DB=/path/to/german.db`. It can run next to Streamlit. Interactive docs: http://127.0.0.1:8000/docs. It listens on 127.0.0.1 only and has no authentication, so keep it local.

| Endpoint | What it does |
|---|---|
| `GET /queue` | Today's plan: at most the daily review goal (default 20, most at-risk first, a short warm-up of easy items after a break of 4+ days), with new items up to the daily cap (default 10, none on the first day back) mixed in after the warm-up: one new item after every two reviews. Same order as the Practice page and `cli.py practice`. `box: null` marks a new item (never answered). Each item has a drill (`drill_type`, `prompt`, `choices` for multiple choice). The answers are not included. `plan` says how far along today is (`done_today`, `remaining`, `done_for_today`, `welcome_back`, `waiting`). `streak` is the daily practice streak (`current`, `longest`, `practiced_today`, `welcome_back`, and a ready-to-show `message`). `xp` is the total XP, `level`, `to_next` and XP earned `today`. `goal` is today's daily goal (`goal`, `done`, `met`); the `streak` block also has the streak `freezes`, `goal_run` and `next_freeze_in`. When today's plan is done, `items` is empty; `extra=true` gives optional "keep going" items (ready and weak ones). Options: `n` (default: the whole plan; 20 with `extra`), `mode` (`mixed`, `translate`, `articles`, `cloze`, `mcq`), `extra`, `source` or `source_prefix` (default: all sources), `seed`. The goal and cap are set under "Daily goal" on the Practice page (`german_pipeline/daily.py`). |
| `POST /answers` | Grade one answer, save it to `attempts` and update the item's review box and due date. Body: `vocab_id`, `drill_type`, `prompt` (as received), `answer` (typed text, or the chosen option for multiple choice), optional `latency_ms`. Returns `correct`, `expected`, `error_tags`, a `note` on typos and umlaut/ß slips, an `example` sentence (`de`, `en`) when the item has one, and the new `review` (`box`, `due_date`, `label`). Also `xp`: what the answer `earned`, the new `total` and `level`, and `level_up` when it reached a new level. And `goal`: `done` of `goal` today, `just_met` when this answer met it, `freeze_earned` when that earned a streak freeze. |
| `/word-trees/*` | The word trees inside the phone app: `GET /word-trees/progress` (every word-tree verb's box and due day), `POST /word-trees/answers` (a quiz/review answer, saved like any answer), `POST /word-trees/intro`, `POST /word-trees/status` ("I know this" / "Still learning" / new) and `POST /word-trees/import` (merge progress saved in a browser once; `dry_run` previews it). |
| `GET /audio/{vocab_id}` | The item with its article (`kind=word`, default) or its example sentence (`kind=sentence`) read aloud in the item's language, as `audio/mpeg`. Made once with the OpenAI TTS model and kept in `$GERMAN_PIPELINE_AUDIO_DIR` (default `audio/` next to the DB). A new clip is transcribed once in its language and compared with its text, with one more try if it does not match; `GERMAN_PIPELINE_CHECK_CLIPS=0` turns this off. 404 when there is nothing to read, 503 when speech is unavailable. |
| `GET /grammar` | The Grammar hub of `lang` (default `de`): its topics (explainers) by level (A1 to B2, empty levels included) and group, with `exercises`, `practised`, `known` and `due` per topic, per level and in total. |
| `/explainers/*` | Grammar explainers with exercises (`german_pipeline/explainers/<language>/`): `GET /explainers` (title, summary, page, language, level, group, `practised`, `known` and `due` counts; optional `language` filter), `GET /explainers/{slug}/exercises` (the next set of 8: due ones first, then new ones; answers not included) and `POST /explainers/{slug}/answers` (`exercise_id`, `prompt`, `answer`; same reply as `POST /answers`). An exercise becomes a review item the first time it is answered and then comes back in `/queue` with drill type `grammar_form` (typed) or `grammar_choice`. The page itself is `GET /app/explainers/{slug}`. |
| `GET /sessions/{id}` | A practice session's accuracy (answers in `lang` only, default `de`) and the change since the previous session with at least 3 answers (`label`, e.g. `▲ +12%  (was 68%)`; `comparable` is false for shorter sessions). Send the same optional `session_id` with each `POST /answers` of a session. |
| `lang` | Every practice endpoint takes `lang` (`de` or `fr`; `language` is the older name), as a query parameter or, for `POST /answers`, in the body. Without it: German, as before. The Reader reads French too (#115); the tutor is German only for now (`422` for another language). See [docs/LANGUAGES.md](docs/LANGUAGES.md). |
| `GET /health` | DB path, schema version and the deployed commit (`commit`, set in the Docker image). 503 when the DB is missing or unreadable. |
| `GET /` → `/app/` | The phone app (below). |

```bash
curl "http://127.0.0.1:8000/queue"
curl "http://127.0.0.1:8000/queue?extra=true&n=5&source=word_trees"
curl -X POST http://127.0.0.1:8000/answers -H "Content-Type: application/json" \
     -d '{"vocab_id": 801, "drill_type": "cloze", "prompt": "…", "answer": "stehe auf"}'
```

**Typed answers** (all UIs, `german_pipeline/grade.py`): a small typo in a word of 5+ letters is accepted and flagged (two in words of 10+ letters); short words and word endings must be exact. Writing `ae`/`oe`/`ue`/`ss` for `ä`/`ö`/`ü`/`ß` is accepted and flagged; a missing or wrong umlaut/ß (`Tur`, `schon` for `schön`) counts as a mistake.

### Running on the Raspberry Pi (Docker)

The API and the phone app also run as a Docker Compose stack on a Raspberry Pi (`Dockerfile`, `compose.yaml`), bound to `127.0.0.1:8010` with the DB in a mounted data folder. The Streamlit admin app and the CLI run in a second service (`Dockerfile.admin`, `127.0.0.1:8011`) against the same DB; both honour `GERMAN_PIPELINE_DB`. A nightly snapshot (SQLite online backup, integrity-checked, kept 14 days) is copied to a second Pi (`scripts/db_backup.py`, `deploy/pi/`). After a merge, `micromamba run -n language_learning_env python scripts/deploy_pi.py` updates the Pi to the latest `main` (fast-forward only, snapshot first, smoke-checked). Setup, updating, start/stop, logs, settings, backups and restore: [docs/PI_HOSTING.md](docs/PI_HOSTING.md).

### Phone app (PWA)

The API also serves a phone-first web app at http://127.0.0.1:8000/ (`phone_app/`: plain HTML/CSS/JS, no build step, same style as `word_trees/`). It runs today's plan as a session: multiple-choice and typed questions, instant feedback with the right answer, typo/umlaut notes and an example sentence, then "done for today" with an optional "keep going" round. The start and end screens show the daily streak and your level with XP; each right answer shows the XP it earned, and a level-up is announced. The daily goal and streak freezes show on the start and end screens, and a 🎯 counter during the session says when the goal is reached. The end screen compares the session's accuracy with the previous session. A 🔊 button next to the right answer and the example sentence reads them aloud (`GET /audio`); a clip is made the first time it is played. Light and dark mode follow the phone, with a toggle in the top bar. All scheduling and grading happen in the engine through `/queue` and `/answers`.

A switch on the home screen picks the language practised (German or French, issue #103); the phone remembers it and the top bar shows its name ("Deutsch", "Français"). The installed app is called **Lingua**. The Reader works for both languages (#115); the word trees and the tutor are German only for now.

The home screen links to the **word trees** (`/app/trees/`): the Wortbäume diagrams, cards, review and quiz, with progress in the same review schedule as today's plan instead of the browser. Progress saved earlier in a browser can be imported once, after a preview (see `word_trees/README.md`).

It also has one **Grammar** card (issue #104) that opens the Grammar hub: the grammar topics by level (A1 to B2) and group, with progress per topic and per level; a level without topics yet says "Coming soon". Each topic is an **explainer** (Konjunktiv II first, issue #42): a page to read and try things out, then a **Practise** button for a short set of typed and choice exercises with feedback that explains the rule. Answered exercises join the review schedule. How to add one: [german_pipeline/explainers/README.md](german_pipeline/explainers/README.md).

It can be installed to the home screen (manifest + a service worker that caches the app shell). Browsers only allow that on `https://` or `localhost`, so the phone uses the Pi's Tailscale Serve address (HTTPS, see [docs/PI_HOSTING.md](docs/PI_HOSTING.md)); over plain `http://` on a LAN address the app works in the browser but can't be installed. App icons are drawn by `python scripts/make_phone_icons.py`.

---

## Project Structure

```
app.py                      # Streamlit entry point + home page
pages/
  1_Vocab_Export.py         # GPT enrichment + 6-format export
  2_Import.py               # File upload → DB import
  3_Practice.py             # Drill session (MCQ + typed-answer)
  4_Stats.py                # Performance charts
  5_Report.py               # Worst-performers report
  6_Export_Pack.py          # Weak-item study pack generator
  7_AI_Agent.py             # GPT chat agent with DB tool calls
  8_Explainers.py           # Interactive grammar widgets
  9_Chat_Import.py          # Tutor-chat paste → triage → review → enrich → DB
german_pipeline/
  storage.py                # SQLite schema, CRUD, stats queries
  drills.py                 # MCQ and typed-answer drill logic
  grade.py                  # Answer grading (typos, umlaut/ß flags, fuzzy long answers)
  ingest_export.py          # File parsing + DB import pipeline
  agent.py                  # Agent tool definitions + run_chat()
  chat_import.py            # Chat pre-clean, LLM triage, DB duplicate check, row building
  api.py                    # FastAPI: today's queue + submit answer + serves phone_app/
phone_app/                  # Phone PWA: daily session screen, manifest, service worker
Dockerfile, compose.yaml    # API + phone app on the Raspberry Pi (docs/PI_HOSTING.md)
requirements-api.txt        # Pinned runtime deps of the Docker image
deploy/pi/                  # systemd units: nightly backup (primary Pi), pull (second Pi)
src/
  anki_vocab_export.py      # Standalone script version of the pipeline
  vocab_export_core.py      # GPT enrichment core (used by pages)
  cache_utils.py            # .xlsx cache validation helpers
assets/
  fonts/                    # Bundled DejaVu Sans TTF (PDF Unicode rendering)
input/
  samples/                  # Sample word lists for testing / golden outputs
output/
  golden/                   # Reference outputs for regression testing
  add/                      # Manually curated TSV files by card type
scripts/
  regen_golden.sh           # Regenerate or verify golden output files
  make_phone_icons.py       # Draw phone_app/icons/*.png
  db_backup.py              # Pi backups: snapshot, status, pull, restore
  deploy_pi.py              # Update the Pi to the latest main from the PC
tests/                      # Smoke tests and integration tests
ui_utils.py                 # Shared Streamlit helpers (sidebar, DB, charts)
```

---

## Database Schema

SQLite database at `output/german.db` (gitignored).

| Table | Description |
|-------|-------------|
| `vocab_items` | Core vocabulary — `de`, `de_mit_artikel`, `en`, `af`, `notes`, `word_type`, `source` |
| `attempts` | Every drill attempt — `vocab_id`, `drill_type`, `is_correct`, `latency_ms`, `error_tags` |
| `examples` | GPT-generated example sentences per vocab item |
| `conversations` | AI Agent conversation history |
| `chat_messages` | Individual chat messages with tool-call payloads |

### Word-tree verbs as practice items

The 127 prefixed verbs from the Wortbäume (`word_trees/data.js`) can be added to `vocab_items` under the `word_trees` source, each with its curated example sentence for the gap-fill drill. Separable verbs get two gaps (`____ ich um zehn Uhr ____` → `stehe auf`). Re-running updates changed verbs and never duplicates them; verbs removed from `data.js` stay in the DB with their history. Needs Node.js.

```bash
micromamba run -n language_learning_env python cli.py import-word-trees --dry-run   # show what would change
micromamba run -n language_learning_env python cli.py import-word-trees             # backs up the DB first
```

Practise them by choosing `word_trees` (or *All sources*) as the vocabulary source, or `python cli.py practice --source word_trees` (today's plan for those verbs; add `--extra` to keep going).

---

## Golden Outputs (Regression Baseline)

`output/golden/` contains reference exports produced from `input/samples/teams_sample_01.txt`. Use them to verify the pipeline hasn't changed behaviour unexpectedly.

```bash
# Regenerate golden files (live API call, incurs cost)
bash scripts/regen_golden.sh

# Structural verification without overwriting
bash scripts/regen_golden.sh --verify
```

Verification checks row count, column names, and source word coverage. Exact diffing is intentionally skipped — GPT is non-deterministic.

<details>
<summary>Manual fallback (if the helper script is not available)</summary>

1. Activate the environment:
   ```bash
   micromamba activate language_learning_env
   ```

2. Copy the contents of `input/samples/teams_sample_01.txt` and paste them as
   the value of `raw_text` in `src/anki_vocab_export.py`.

3. Run the script:
   ```bash
   micromamba run -n language_learning_env python src/anki_vocab_export.py
   ```

4. Copy the timestamped output files into `output/golden/` with the canonical filenames.

</details>

---

## Environment

Dependencies are managed via `environment.yml`. Key packages:

- `streamlit>=1.35` — UI framework
- `openai` — OpenAI API client (model set via `OPENAI_MODEL`, see below)
- `python-docx` — DOCX export
- `fpdf2` — PDF export (Unicode via bundled DejaVu Sans)
- `plotly>=5.0` — Charts
- `pandas`, `openpyxl` — Data handling and XLSX I/O

See [CLAUDE.md](CLAUDE.md) for Claude Code–specific guidance on working with this codebase.
