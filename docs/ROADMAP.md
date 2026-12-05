# Roadmap: one German learning app

The goal is a single app for learning German that works on a phone. It should bring together the good parts of Anki, Duolingo, Busuu and LingQ, with the material from my own lessons at its centre.

## Principles

1. **Understand, then practise, then recall.** Explain a concept simply, let me experiment with it, and only then drill it. The word trees and the Konjunktiv II explorer are examples of this.
2. **Producing German matters more than recognising it.** My current numbers show the gap: 91% correct on multiple-choice English→German but 13% when I type the answer. Drills should get me typing whole forms, including separable verbs split across a sentence and articles.
3. **Material from my own lessons comes first.** Words from tutor chats and lessons should be cleaned up and added with very little effort.
4. **Small, daily and fun.** Streaks, a daily goal and short sessions, but never at the cost of actual understanding.

## What to take from each app

| From | Feature | Where it goes here |
|---|---|---|
| Anki / AnkiDroid | Spaced repetition, review on your own content | One review queue across all items (the Leitner boxes from `word_trees/` now, possibly FSRS later) |
| Duolingo | Streaks, streak freezes, daily XP goal, bite-sized sessions | App shell (M3) |
| Busuu | Short grammar explanations, corrections from real people | Explainers, tutor corrections from chat import (M1) |
| LingQ | Reading real texts, tapping unknown words to save them | Reader (M5) |
| Own tools | Prefix trees, typed production drills, weak-spot reports, AI agent | Already built; to be unified |

## Architecture

- **Engine:** `german_pipeline/` with SQLite, which already holds the vocab, attempts and examples. All learning logic lives here so every UI can share it.
- **API:** a small FastAPI layer over the engine (M3).
- **Phone UI:** a phone-first web app that can be installed on the home screen (a PWA), growing out of the `word_trees/` front-end code.
- **Desktop and admin:** the Streamlit app stays for imports, stats and the AI agent until the phone app replaces those pages.
- **Access from the phone:** the app and the one database run all the time on a Raspberry Pi at home (`pi5-homelab-01`, Docker Compose), and the phone reaches it over Tailscale (HTTPS, tailnet only). That's free and private and works with the PC off. The Streamlit admin runs on the same Pi against the same DB; the PC is a browser and the development machine. Setup: [PI_HOSTING.md](PI_HOSTING.md). Cloud hosting can wait until it's needed.

## Milestones

### M1: Smart chat import (in progress)
Paste text copied from the Teams chat with my lecturer. The tool:
- removes timestamps, "Edited" markers and speaker names;
- sorts every line into one kind: word, phrase, sentence, correction (`besitzen --> haben`), definition (`X = Y`), homework/admin, chit-chat, or not German;
- extracts and cleans up the part worth learning, including fixing typos and capitalisation;
- flags anything already in the DB;
- lets me approve or edit each line, then enriches the approved ones with GPT and saves them, tagged with their source.

Code: `german_pipeline/chat_import.py` holds the logic; `pages/9_Chat_Import.py` is the Streamlit page for now.

After tuning it on real chats (#28), the same import comes to the phone app (#37, moved here from M3 on 2026-11-30).

### M2: One review system, stored in SQLite
- Move spaced repetition (boxes, due dates, new words per day) into `storage.py`, with one review queue covering the 620+ vocab items and the word-tree verbs.
- Word-tree answers are saved to `attempts`, so the Stats and Report pages and the agent can see them.
- Practice moves from "weakest words first" to "due words, then weak ones".

### M3: API and phone app shell
- FastAPI endpoints: today's queue, submit an answer, stats. (Chat import on the phone moved to M1, #37.)
- PWA: a daily session screen, streak plus streak freezes (earned for meeting the daily goal, used up automatically on a missed day), a daily goal, and the word trees as a module.
- Set up access from the phone over Tailscale.

### M4: Better drills and content
- Typed production drills, including separable verbs (`Ich ___ um 7 ___` → *stehe … auf*), articles and plural forms.
- Generate word trees from my own verbs (e.g. *auftauchen* → a *tauchen* tree), with drafts checked by `validate.js` before I approve them.
- Fill in `word_type` and example sentences for existing vocab.
- Move the explainers into the PWA (Konjunktiv II first), each followed by short exercises.

### M5: Input and conversation
- Reader: paste or import a text, tap words to save them, and see which words are new and which I already know.
- AI tutor chats built from my own weak spots, ending with corrections that get saved back into the review queue.

### More than one language (2026-12-05)
The same app now also teaches French, from A1 to B2, next to German. One app, one database and one Pi; the phone switches between the languages. Epic #95 lays the groundwork (a language on every word, a language profile, a shared streak, the Grammar hub, the language switch); epics #96 to #99 add French level by level. Decisions and how the code tells the languages apart: [LANGUAGES.md](LANGUAGES.md).

## Decisions so far (2026-11-28)
- Platform: a PWA with a Python API, keeping the existing engine and SQLite.
- Phone access in the first version: home PC plus Tailscale. *Replaced on 2026-11-29 (epic #67):* the Raspberry Pi is the home of the app and of the database, backed up nightly to a second Pi; the PC no longer serves the app.
- Chat input: paste copied text. Screenshots and Graph API sync aren't planned for now.
- First milestone: smart chat import.
- *2026-11-30:* Chat Import on the phone (#37) moved from M3 to M1, next to its blocker #28; M3 closes once the word trees are in the phone app (#36).
- *2026-12-05:* French joins German in the same app (epic #95, see [LANGUAGES.md](LANGUAGES.md)).
