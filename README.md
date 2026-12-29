# Lingua · German and French practice

Lingua turns vocabulary from your lessons and reading into a daily practice plan. Answer on your phone, review your progress in Streamlit, or practise in the terminal. All three use the same SQLite database.

[Quick start](#quick-start) · [Daily practice](#daily-practice) · [Add vocabulary](#add-vocabulary) · [OpenAI settings](#openai-settings) · [CLI](#command-line) · [API](#practice-api) · [Raspberry Pi](#raspberry-pi)

## Quick start

Try a German session with 22 entries from the [sample workbook](output/golden/2026-02-24_10-23_full_vocab_export.xlsx). You need [micromamba](https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html) and a browser. Importing the workbook and grading answers work without an API key.

Run these steps from the repository root in the same terminal.

**1. Create the Python 3.11 environment** from the project’s dependency file. [environment.yml](environment.yml)

```sh
micromamba env create -f environment.yml
```

**2. Choose a local database.** Set the path for your shell so the demo uses its own file.

| Shell | Command |
| --- | --- |
| PowerShell | `$env:GERMAN_PIPELINE_DB = "output/demo.db"` |
| Bash or Zsh | `export GERMAN_PIPELINE_DB=output/demo.db` |

**3. Initialise the database and import the workbook.** The import should report 22 rows on the first run.

```sh
micromamba run -n language_learning_env python cli.py init
micromamba run -n language_learning_env python cli.py import-table --path output/golden/2026-02-24_10-23_full_vocab_export.xlsx --source demo
```

**4. Start the phone app.** FastAPI serves the interface directly from [phone_app/](phone_app/).

```sh
micromamba run -n language_learning_env python -m uvicorn german_pipeline.api:app --port 8000
```

Open [Lingua on localhost](http://127.0.0.1:8000/) and choose **Deutsch → Start**. A fresh demo offers 10 new items. You can practise more entries with **Keep going**.

## Daily practice

<p align="center">
  <img src="docs/screenshots/home.png" width="280" alt="Lingua home screen with Deutsch selected, ten new items and the Start button">
  <img src="docs/screenshots/feedback.png" width="280" alt="A German translation marked Almost, with the expected answer, five XP and a review due today">
</p>

1. Choose **Deutsch** or **Français**. Each language has its own vocabulary, daily goal and new-word limit. Your streak and XP combine both languages.
2. Select **Start**. Pick an option or type an answer and press **Check**. Use the accent keys below the input for characters such as *ü* and *é*.
3. Read the feedback and select **Continue**. In the example above, Lingua expects *der nicht-fiktionale Text* with the article. The near miss earns 5 XP. Choose **Keep going** to try the item again today.
4. At the end, check your accuracy or choose **Keep going** for extra practice. Lingua compares sessions once each has at least three answers.

The default plan prioritises up to 20 reviews and mixes in up to 10 new items, one after every two reviews when both are available. After four or more days away from a language, the first session starts with familiar words. Set the limits under **Practice → Daily goal** in Streamlit or with the [CLI](#command-line). [Language and scheduling rules](docs/LANGUAGES.md)

### Read, chat and study grammar

<img src="docs/screenshots/reader.png" width="280" align="right" alt="Reader highlights Tennisplatz in a German paragraph and shows the article, English meaning and original sentence">

- **Reader** lets you paste a German or French text and tap a word for its meaning. Try *Der Tennisplatz ist heute geschlossen.* The demo already contains *der Tennisplatz*, so this lookup works locally. Save unfamiliar words with their sentences for later practice.
- **Tutor** uses due and difficult words in conversation. Save corrections as cards and choose **Practise them now** to review them.
- **Grammar** groups topics by level from A1 to B2. Choose a topic and select **Practise**. Answered exercises join your review schedule. [Grammar topics](german_pipeline/explainers/README.md)
- **Word trees** shows German verb families by prefix. Use the diagrams, cards and quizzes to study related verbs. [Word trees and progress import](word_trees/README.md)

To start French practice with the German demo, switch to **Français** and save a word from a French text in Reader. New lookups and Tutor use the [OpenAI settings](#openai-settings).

<br clear="all">

## Add vocabulary

Open the Streamlit dashboard in a second terminal. Set the same `GERMAN_PIPELINE_DB` path there first so both apps share your progress.

```sh
micromamba run -n language_learning_env streamlit run app.py
```

| What you have | Where to start |
| --- | --- |
| German spreadsheet | **Import** accepts XLSX, CSV or TSV with at least `Deutsch` and `Englisch` headers. Add `Deutsch mit Artikel` for nouns. |
| Anki export | In **Import**, select Anki for a headerless CSV or TSV with two columns, Front and Back. |
| German words or phrases | In **Vocab Export**, paste one item per line. Review the generated translations and notes, then choose **Import to DB** or download a file. |
| Tutor chat | In **Chat Import**, paste the conversation, review suggested words and corrections, check duplicates and save the selected items. |
| German or French text | Choose the language in Lingua, open **Reader** and save words in context. |

**Vocab Export** supports TSV for Anki, CSV and XLSX for spreadsheets, Markdown for notes, and DOCX or PDF for printing.

In Streamlit, use **Practice** for drills, **Stats** for accuracy over time, **Report** to find difficult items and **Export Pack** to download those items as CSV or TSV. **AI Agent** answers questions about your vocabulary.

## OpenAI settings

For enrichment, Chat Import, AI Agent, Tutor, new Reader lookups and speech generation, add `OPENAI_API_KEY` to the repository's local `.env` file. Restart the running apps after changing settings. Check the connection in the Streamlit sidebar under **OpenAI** or run the following command.

```sh
micromamba run -n language_learning_env python cli.py llm-check
```

| Optional variable | Purpose | Default |
| --- | --- | --- |
| `OPENAI_MODEL` | Enrichment and chat processing | `gpt-6-luna` |
| `OPENAI_AGENT_MODEL` | AI Agent | `OPENAI_MODEL` |
| `OPENAI_FAST_MODEL` | Short requests such as Reader lookups | `OPENAI_MODEL` |
| `OPENAI_TTS_MODEL` | Speech generation | `gpt-4o-mini-tts` |
| `OPENAI_TTS_VOICE` | Pronunciation voice | Language profile |
| `CHAT_TUTOR_NAME`, `CHAT_MY_NAME` | Chat Import speaker names | Blank |

The first tap on a speaker button generates an MP3. Later plays use the cached clip in `audio/` beside the database, or in `GERMAN_PIPELINE_AUDIO_DIR` if set. See [model selection](german_pipeline/llm.py) and [speech generation](german_pipeline/tts.py).

## Command line

Run commands inside the environment or prefix them with `micromamba run -n language_learning_env`. The CLI uses `GERMAN_PIPELINE_DB` unless you pass `--db PATH`.

```sh
python cli.py plan
python cli.py practice --n 5
python cli.py practice --extra
python cli.py stats --source pipeline:demo
python cli.py goal 25 --language fr --new-per-day 10
```

- `practice` runs today's German plan. Use `--source pipeline:demo` to limit it to the sample import, or `--extra` for a separate round after the plan.
- `plan`, `goal`, `stats`, `report` and `export-pack` accept `--language fr`. German is the default. Save French vocabulary before running `python cli.py stats --language fr`.
- `python cli.py --help` lists commands. Add `--help` after a command for its options.

### German word-tree verbs

With Node.js installed, preview the import and then add the verbs and their example sentences. Repeating the import updates existing entries and preserves practice history.

```sh
python cli.py import-word-trees --dry-run
python cli.py import-word-trees
python cli.py practice --source word_trees
```

## Practice API

The [FastAPI service](german_pipeline/api.py) requires an existing database. Use `python cli.py init` to create one. The local server listens on loopback and has no built-in authentication. Open the [interactive API reference](http://127.0.0.1:8000/docs) while it runs.

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Check database availability, schema version and deployed commit. |
| `GET /languages` | List language profiles and interface settings. |
| `GET /queue?lang=fr&n=5` | Fetch up to five French questions without the answers. Omit `lang` for German. |
| `POST /answers` | Grade an answer, save the attempt and update the next review date. |
| `GET /sessions/{id}` | Compare accuracy with the previous qualifying session. |
| `GET /audio/{vocab_id}` | Play the word or request its example with `?kind=sentence`. |
| `GET /grammar`, `/explainers/*` | Browse topics, fetch exercises and submit answers. |
| `/reader/*`, `/tutor/*`, `/word-trees/*` | Analyse text, look up words, chat, save cards and sync word-tree progress. |

For `POST /answers`, copy `vocab_id`, `drill_type` and `prompt` from the queue item and supply `answer`. Reuse one `session_id` across a session to compare results. If you send `lang`, it must match the item.

## Raspberry Pi

The hosted setup runs the API and Lingua on port 8010 and Streamlit on port 8011. Both Docker Compose services share the Pi's local SQLite file. Tailscale Serve provides private HTTPS access and lets you install Lingua from the browser's **Add to Home Screen** menu. Practice requires a connection to the API.

For development, use a local database or a copy of a backup. The default `output/german.db` on the development PC is an archive. Keep the live database on the Pi so SQLite can lock it locally. [Setup, deployment, backups and restore](docs/PI_HOSTING.md)

## Project guide

| Path | Contents |
| --- | --- |
| [phone_app/](phone_app/) | Mobile interface, Reader, Tutor and service worker |
| [app.py](app.py) and [pages/](pages/) | Streamlit dashboard, imports, reports and exports |
| [cli.py](cli.py) | Terminal practice, imports and administration |
| [german_pipeline/](german_pipeline/) | Shared scheduling, grading, language profiles, storage and API |
| [tests/](tests/) | Practice engine, API and interface checks |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Planned work |

The database stores vocabulary in `vocab_items`, answers in `attempts`, review dates in `review_state` and sentences in `examples`. The legacy `de` and `de_mit_artikel` columns hold the word in its own language. The `language` column distinguishes German and French. [Data model](docs/LANGUAGES.md#how-the-data-tells-languages-apart)

### Check vocabulary exports

Run `bash scripts/regen_golden.sh --verify` with an API key to compare a fresh export against the [reference files](output/golden/). It checks row counts, headers and source words. Both modes make live API calls. Running without `--verify` replaces the reference files.
