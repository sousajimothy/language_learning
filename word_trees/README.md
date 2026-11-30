# Wortbäume: German verb trees

Like a kanji decision tree, but for German verbs. There are 18 root verbs and 127 prefixed verbs. Each page starts from one root verb (*stehen*, *halten*, …) and shows how each prefix sends it in a new direction (*auf-*, *ver-*, *ent-*, …). Every branch also explains **why** the prefix produces that meaning.

## Run

No build step and no dependencies. Either:

- double-click `index.html`, or
- serve it from the repo root: `python -m http.server 8611 --directory word_trees`, then open http://localhost:8611

## Features

- **Index**: one tile per root verb, with search (German or English; umlauts are optional, so `uberleg` finds *überlegen*), a CEFR level filter and a bonus-word toggle.
- **Diagram view** (`#/d/<verb>`, the "Trees" tab): a clean picture of one tree, in the style of the kanji diagrams. The root verb sits on the left and dashed arrows lead to each prefixed verb. Each arrow is labelled with its prefix and what that prefix adds (`+ auf- up`), and each verb's meaning is shown on the right. Click a word to hear it, click a meaning to open its details, hover over a branch to highlight it, or use Print to save the diagram as a PDF. On a phone it switches to a vertical layout.
- **Card view** (`#/w/<verb>`): the same tree as expandable cards. Each card shows more meanings, the Perfekt form, stress, the "Why" mnemonic, a usage note, and an example sentence with the verb parts highlighted. Press `D` to switch between the diagram and the cards.
- **Hide meanings** (`H`): blurs the English, the mnemonic and the notes. Click any blurred item to reveal it.
- **Pronunciation**: every verb and example sentence has a pre-recorded German audio clip in `audio/`, so it sounds the same on any device. If a clip is missing, a German browser voice is used, with natural voices such as *Microsoft Katja (Natural)* or *Google Deutsch* preferred. If the browser has no German voice either, the speaker shows as crossed out, and clicking it explains how to install one. The app never falls back to an English voice, which would read German as English.
- **Prefix guide**: a table comparing separable and inseparable verbs (stress, word order, ge-, zu-infinitive), plus one page per prefix that lists that prefix across every root (e.g. all *ver-* verbs).
- **Daily review** (`#/review`, the "Review" tab; the badge shows how many words are waiting): spaced repetition with Leitner boxes.
  - Each correct answer on a due word moves it up one box. The gap before its next review grows from 1 day to 3, 7, 16, 35 and 80 days.
  - A wrong answer sends the word back to box 0. It comes back later in the same session, up to twice.
  - New words come in at a daily limit you can change (0, 5, 10, 15 or 20). Each one first gets an intro card (meaning, mnemonic, example, Perfekt, stress), and you're quizzed on it two intros later.
  - New words start at the easiest level. The level filter on the index decides which levels they come from, so set it to B1 or B2 to concentrate on those.
  - When you're done for the day, a chart shows how many words are due on each of the next 7 days.
- **Practice quiz**: German→English, English→German, fill the gap, or mixed. Wrong answers are taken from the *same tree* where possible, so you have to know which prefix is right. Quizzes can cover one tree, one prefix, everything, or only the words you're still learning. Getting a word wrong here also sends it back to box 0. Getting it right only moves it up if it was due anyway, so practising can't push a word's next review further away than it should be.
- **Progress**: a word counts as known once it reaches box 3, meaning it survived a 7-day gap. "I know this" on a card puts a word straight into box 3, and "Still learning" sends it back to box 0. Each card also shows when the word is next due. Opened on its own, everything is saved in `localStorage`, so it only exists in the browser you used.
- **Inside the phone app** (issue #36): the practice API serves this app at `/app/trees/` (the phone app's home screen links to it). There, progress is the shared review schedule in the database instead of `localStorage`: it's loaded from `GET /word-trees/progress`, and every answer, intro card and "I know this" / "Still learning" goes to the API (`/word-trees/*`). Answers are saved like any other answer (drill types `wt_de_en`, `wt_en_de`, `wt_cloze`), so they count for today's plan, the streak, XP, the daily goal and the session comparison. The brand mark leads back to today's session.
- **Moving progress into the app (once)**: progress saved in a browser can be imported after a preview. In the app, "Your progress" at the bottom of the verb list offers to import progress this browser saved earlier, or a progress file. Opened on its own, the same panel has "Download progress file". Per verb the more recent review wins; no answers are invented, so XP and streaks don't change (`german_pipeline/word_tree_progress.py`).
- Light and dark mode, a phone layout, and keyboard shortcuts (`←`/`→`, `H`, `Q`, `/`, `Esc`, `1`–`4`, `Enter`).

## Editing the data

All content is in `data.js`. To add a root verb, add an entry to `WORD_TREES`. Give each branch a short `cue` (1–3 words, about 14 characters at most) for its diagram arrow. Longer cues bend around the curve of the arrow. In an example sentence, wrap the verb parts in `{braces}`: `{Stehst} du früh {auf}?`. The braces are used for highlighting and for the gap-fill questions. A new prefix also needs an entry in `PREFIXES`.

After editing, run `node validate.js`. It checks for missing fields, cues that are too long, words that don't start with their prefix, prefixes missing from `PREFIXES`, braces that don't match, and duplicate words.

Then generate audio for any new or changed text, from the repo root:

```bash
micromamba run -n language_learning_env python cli.py word-tree-audio
```

This only creates audio for text that has no clip yet. Clip names are based on the text, so editing a sentence gives it a new clip. Each new clip is checked with speech recognition: it must be heard as the right German, or it's regenerated (up to 4 tries). Clips that never pass are listed so you can listen to them yourself; recognition is often wrong on very short words, so a listed clip may be fine. Other options:
- `--dry-run` lists what would be generated.
- `--prune` deletes clips no text uses any more.
- `--recheck` re-verifies existing clips.
- `--force` regenerates everything, e.g. after changing the voice.
- `--redo <text>` re-records one text (repeatable). Use it when a clip sounds wrong, which speech recognition can miss: *erziehen* was read as "ere-ziehen" and still passed. If re-recording alone doesn't fix it, first add a pronunciation note for that text to `PRONUNCIATION_HINTS` in `german_pipeline/tts.py`.

Model and voice come from `OPENAI_TTS_MODEL` (default `gpt-4o-mini-tts`) and `OPENAI_TTS_VOICE` (default `marin`) in `.env`.
