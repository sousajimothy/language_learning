# Languages

The app started as a German trainer and now holds French as well (epic #95). German keeps working exactly as before; French is added level by level, from A1 to B2 (epics #96 to #99).

## Decisions (2026-12-05)

- **One app, one database, one Pi.** The phone switches between languages. The review queue, the words, the grammar topics, the Reader and the tutor follow the active language.
- **One streak and one XP total** for both languages. Each language has **its own daily goal and new-word cap**.
- **French words come from AI-drafted CEFR lists** (A1 about 600, A2 about 600, B1 about 1000, B2 about 1200 words). Validation scripts check them and I approve them in batches before they go into the database.
- **Grammar topics sit behind one Grammar card**, grouped by language, level (A1 to B2) and topic group. Konjunktiv II moves in there.
- **French covers** grammar topics, French drills (gender, conjugation, accents), the Reader and the AI tutor in French, Chat Import for French, and French word families like the German word trees.
- **Names stay as they are:** `german_pipeline`, `german.db`, `GERMAN_PIPELINE_DB` and the compose project `german-practice`. Renaming can come later if it's ever worth it.

## How the data tells languages apart

- `vocab_items.language` (schema v6, #100) holds `'de'` or `'fr'`. It defaults to `'de'`, and the v6 migration gave every existing row `'de'`. `attempts`, `review_state` and `examples` follow their word through `vocab_id`, so they need no column of their own.
- The `de`, `de_mit_artikel` and `examples.de_sentence` columns hold the word or sentence in the item's own language, French included. They keep their names so German code and the golden tests stay unchanged.
- Imports match existing words by spelling and English **within one language** (`ingest_export.upsert_vocab_items(..., language=...)`), so French *chat* and German *Chat* are two different items.
- Every query that builds a queue, the daily plan, stats, weak items, the review forecast or the Reader and tutor word lists goes through `storage.vocab_filter`, which adds `v.language = ?`. Without a language argument it means German (`storage.DEFAULT_LANGUAGE`). Pass `language=None` to see every language.
- The noun check behind the article boost (`notes LIKE '%Substantiv%'`, `der`/`die`/`das`) only applies to German items.
- Grammar-topic exercise rows take the language of their topic (`Explainer.language`, `"language"` in the topic JSON, default `de`). Reader saves, tutor corrections and word-tree verbs are German for now (`reader.LANGUAGE`, `tutor.LANGUAGE`).

## Still to come in epic #95

- #101: a language profile (articles, special characters, TTS voice, prompts) for German and French.
- #102: the shared streak and XP, with the daily goal and new-word cap per language.
- #104: the Grammar hub.
- #105: French enrichment and pronunciation.
- #103: the language switch in the phone app, the API and Streamlit. Until then, every screen shows German.
