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
- The noun check behind the article boost uses each item's own language: `Substantiv` and `der`/`die`/`das` for German, `nom` and `le`/`la` for French (`languages.noun_sql_case`).
- Grammar-topic exercise rows take the language of their topic (`Explainer.language`, `"language"` in the topic JSON, default `de`). Reader saves take the language read (#115: `reader.save(..., language=)`), tutor corrections the language of the chat (#119: `tutor.save(..., language)`); word-tree verbs are German for now.

## Language profiles

Everything that differs between languages lives in one profile per language: `german_pipeline/languages/de.py` and `fr.py` (#101). Code asks the profile instead of hard-coding German: `languages.get("fr")`, or `languages.for_item(item)` for a vocab item (its `language`, German when missing). A profile holds:

- the name, native name and short label ("German", "Deutsch", "DE");
- articles and gender: the article prefixes of a dictionary form, the gender of each article, the options of an article drill, the indefinite articles, and for French the elision rule (`le`/`la` become `l'` before a vowel or a mute *h*, not before an *h aspiré* or a *y*);
- the noun check (Python and SQL) and the words Chat Import strips before it compares terms;
- the answer normaliser and the accent policy used in grading: which spellings without the special letters are accepted (German `ae` for `ä`; French `oe` for `œ`), the error tag (`umlaut`, `accent`) and its feedback wording;
- the accent keys shown under typed answers, the greetings and the wording of drills and the phone app;
- the TTS voice and instructions, and prompt fragments (language name, level wording, JSON keys, and for the tutor what to correct and an example note);
- the tutor's suggested topics (`tutor_topics`, #119).

The phone app gets its part from `GET /languages`.

### Drill type names

Drill types keep their German-era names in every language: `en_to_de` means "English → the item's language", `article` and `mcq_article` "the item's article", `mcq_en_to_de` "pick the word in the item's language". The language comes from the item, so attempts, XP, practice modes and stats need no new names, and German history stays as it is. A drill that only one language has gets its own name (`sep_verb` is German; French gender and conjugation drills come with #109 and #110).

In French only nouns shown with `le` or `la` get an article drill: `l'` and `les` don't show the gender.

### Adding a language

Add one module, for example `german_pipeline/languages/es.py`, with `PROFILE = Profile(code="es", ...)`. The registry finds it on its own; `tests/test_language_profiles.py` checks that every module is a profile. Rows of that language get `vocab_items.language = 'es'`.

## Daily goal, streak and XP

Each language has its own plan, daily goal and new-word cap (#102). The streak and XP are shared.

- **Settings.** German keeps the keys it had before (`daily_review_goal`, `new_per_day` in `settings`), so its values carry over unchanged. Another language adds its code: `daily_review_goal:fr`, `new_per_day:fr`. A language without its own values starts from the defaults (`daily.setting_keys`, `get_settings(con, language)`, `set_settings(..., language=)`).
- **Goal days.** `goal_days` is keyed by day *and* language (schema v7). An answer counts towards the goal of its item's language, and the day is stored for that language once its goal is met. The v7 migration gave every day stored before `'de'`.
- **Streak.** A day counts as a goal day when the goal was met in at least one language. Practising either language keeps the streak alive, and freezes are earned and used across both: German on Monday, French on Tuesday and German on Wednesday are three goal days in a row. A day where both goals were met still counts once.
- **XP** is the sum over every answer, in every language.
- **Welcome back** looks at the gap since the last answer in *that* language: coming back to French after a week of German starts French gently, without new words that day.
- The API takes `lang` on `GET /queue` (its plan and goal; `422` for an unknown code). `POST /answers` counts towards the item's own language; a `lang` that does not match the item is refused with `422`. The CLI has `plan --language` and `goal --language [--new-per-day N]`. Home, Practice and Stats follow the language picked in the sidebar (#103).

## Grammar topics

Grammar topics (explainers) live in one folder per language: `german_pipeline/explainers/de/`, `.../fr/` (#104). Each topic's JSON names its `level` (A1 to B2), `group` and `order`; the folder decides its language. The phone's Grammar card opens the hub of the active language (`GET /grammar?lang=`), with every level listed and the empty ones marked "Coming soon". Konjunktiv II is a German B1 topic in the *Verbs* group; its slug, page URL and exercise rows did not change, so its progress carries on.

## Enrichment and pronunciation

`python cli.py enrich-vocab` (#39) sends the items that are not enriched yet in batches of one language each, with that language's prompt (#105). German keeps its prompt and fields exactly as before. A French item also gets, where the field is empty:

- `de_mit_artikel`: the dictionary form with `le` / `la`, elided by the profile (`l'école`, but `le héros`). It is filled when it is empty or only repeats the bare word.
- `plural` for nouns (`les écoles`), `word_type`, `en`.
- `notes`: the part of speech and gender (`noun, feminine`), the feminine of adjectives (`adjective, feminine: grande`) and remarks such as an aspirated h, an irregular plural or a false friend. They are added after existing notes. The gender follows `le` / `la` when the article shows it.
- one or two example sentences at the item's CEFR level when its source names one at the end (`cefr:fr:A1`, `pipeline:fr_b2`; `enrich.item_level`), else at A2.
- Afrikaans (`af`) only with `enrich-vocab --afrikaans`; it is off by default. German items get Afrikaans when they are imported, as before.

`--language fr` enriches only French items; `--dry-run` and `--preview N` work as before.

Speech uses the profile's voice and instructions (`tts.py`), so French is read by a French speaker with French instructions. The practice app gets clips from `GET /audio/{vocab_id}?kind=word|sentence`: the item with its article or its example sentence, made on first use and kept as MP3 files in `$GERMAN_PIPELINE_AUDIO_DIR` (default `audio/` next to the database: `output/audio/` on the PC, `/data/audio` in the container on the Pi). The phone shows a 🔊 button next to the answer and the example, for German and French (#132; German uses the German voice instructions of its profile). A clip is made the first time someone taps the button, then served from disk. Grammar exercises and contrast cards have no button.

A lone word can come out in another language, so each new clip is checked once (#133): `tts.openai_check_clip` transcribes it with its language given (`gpt-4o-transcribe`) and compares the words with the text (a word must match exactly, a sentence by word overlap, as for the word trees). If it does not match, the clip is made once more with the same instructions; if that does not match either, the closer of the two is kept and the API logs a line with the text, what was heard and the file name, so someone can listen to it. The learner always gets a clip, and a check that cannot run (no key, network) only logs. A clip already on disk is served without a new check. `GERMAN_PIPELINE_CHECK_CLIPS=0` (or `off`) turns the check off; the tests keep it off (`tests/conftest.py`) and use a fake transcriber.

## French verb tables

`german_pipeline/fr_verbs.py` (part of #110) conjugates French verbs without an NLP package or an LLM: the présent, imparfait, futur and conditionnel, the past participle with agreement (*pris, prise, pris, prises*) and the present participle. Regular -er verbs include the spelling changes (*commençons, mangeons, lève, appelle, jette, préfère, nettoie, paie/paye*); any other -ir verb follows *finir*, any other -dre verb follows *vendre*. About 150 irregular verbs are in families that share a model (*venir* → *devenir, tenir, obtenir…*; *prendre* → *apprendre, comprendre…*), and an unlisted compound with a family's ending follows it too (*redevenir*). A verb the tables can't conjugate (*coudre*, most -oir verbs not listed) gives `None` rather than a guess. `forms(infinitive)` lists every form, with accepted spellings (*paye, préfèrerai, connait*), for the French Reader (#115); `conjugate(infinitive, tense)` and `with_pronoun` (*j'aime, je m'appelle, je hais*) are for the présent drill (#110). It lives next to `sep_verbs.py` because every module in `languages/` is a profile.

## Switching language

- **API.** `GET /queue`, `GET /sessions/{id}`, `GET /grammar`, `GET /explainers` and the Reader and tutor endpoints take the query parameter `lang` (`?lang=fr`); `POST /answers` takes `lang` in the body (#103). The older name `language` still works; giving both with different values, or an unknown code, is a `422`. A client that sends neither gets German, exactly as before. A session (`/sessions/{id}`) counts the answers in its language only, and is compared with the previous session in that language.
- **Phone app.** The home screen has a switch with one button per language (`DE Deutsch`, `FR Français`). The choice is kept on the device (`localStorage`) and sent as `lang` with every call. The top bar shows the language's own name; greetings, the answer placeholder, the accent keys and the "right answer" wording (`app_correct`, `app_correct_slip`) come from the profile. Grammar, the Reader and the tutor are shown for every language; the word trees only for German. The installed app is called **Lingua** (`manifest.json`, `index.html`).
- **Streamlit.** The sidebar has a *Language* select box. Home, Practice, Stats, Report and Export Pack (#131) show that language's plan, daily goal, words and answers; the daily goal saved on the Practice page is that language's. A Practice session keeps the language it started in. The streak and XP stay shared.
- **Latest import.** "Auto (latest pipeline)" means the latest import *of that language* (`storage.get_latest_pipeline_source(con, language)`), so French pages never narrow to a German file or the reverse. On the command line, `stats`, `report` and `export-pack` take `--language` (default `de`); `practice`, `focus` and `generate-examples` stay German.
- **German only for now.** French word families (the word trees) are #120.

## French Reader

The Reader reads French with `?lang=fr` (#115; `german_pipeline/reader.py`, every step takes `language`). German reading is unchanged.

- **Words.** An elided word is split from the next one (*l'école* → *l'* + *école*; also *d' j' m' t' s' c' n' qu' jusqu' lorsqu' puisqu' quoiqu'*), so the tappable word is the noun or verb; *aujourd'hui* stays whole. An inversion or imperative is split at its pronoun (*a-t-il*, *dis-moi*, *est-ce*, *va-t'en*) unless the whole word is one of your items (*rendez-vous*); *peut-être* and *grand-mère* stay whole. Initials (*M. Dupont*) don't end a sentence.
- **Forms.** Verbs from the French verb tables (`fr_verbs.forms`: *prenons, pris, finissaient, levées*), nouns with *-s*, *-x* and *-al* → *-aux* and the stored plural, adjectives with their feminine and plural forms (*heureuses*, *belle*, *beaux*). Articles and *se* / *s'* are stripped from the head words, and case decides nothing.
- **Status.** Only French items are matched, with their own schedule: a known German *Chat* never marks the French *chat*. Common words (*le, la, l', est, et, …*) not in the database count as known.
- **Lookup and save.** The lookup prompt is built from the French profile (`reader.lookup_prompt`) and asks for English notes; no Afrikaans. Lookups are cached per language. A saved word is a French item (`language = 'fr'`, source `pipeline:reader`) with its sentence as the example.
- **Phone.** The Reader card is on the home screen for every language; the Reader page sends the language picked there, shows its name, and keeps one pasted text per language.

## French tutor

The AI tutor chats in French with `?lang=fr` (#119; `german_pipeline/tutor.py`, every step takes `language`). German chats are unchanged: same prompt (`tutor.SYSTEM_PROMPT`), same matching, same cards.

- **Words in play.** Due and weak French words, like German (`tutor.pick_targets(..., language=)`). Words of the other language are never targets: sending German ids with `lang=fr` is a `422`.
- **Prompt.** Built from the profile (`tutor.system_prompt`, `tutor.OTHER_PROMPT`): the language's name, what to correct (`prompt["tutor_problems"]`: gender and agreement, être or avoir, elision, accents, …) and an example of a kind note (`prompt["tutor_note_example"]`). Same tone as German (#59): a correction is a more natural way to say it, never "wrong".
- **Level.** The tutor writes for the learner's French level (`tutor.learner_level`): the highest CEFR level with at least 20 practised words whose source names it (`cefr:fr:A2`, `enrich.item_level`), otherwise the lowest level among the practised words, A1 when none names a level. Grammar exercises and contrast cards don't count.
- **Words used.** Single words with the French Reader's rules (verb tables, elision: *j'ai pris* uses *prendre*). A phrase counts when it is written out in full or when its words are in one sentence, in any form (*j'en ai besoin* uses *avoir besoin de*); its first word alone (*j'ai*) doesn't.
- **Topics.** Suggested topics come from the profile (`tutor_topics`): *La vie quotidienne*, *Le travail*, …
- **Cards.** Saved corrections are French contrast cards (`language = 'fr'`, source `pipeline:tutor`) with the corrected sentence as the example. They come up in the French plan, and "Practise them now" asks `GET /tutor/cards?lang=fr`. A card already saved in French is reported as a duplicate; the same words saved in German are a different card.
- **Phone.** The Tutor card is on the home screen for every language. The tutor page sends the language picked there, shows its name, has the accent keys of the language under the message box, and keeps one chat per language (German keeps its old key).
