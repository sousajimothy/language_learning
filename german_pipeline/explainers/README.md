# Explainers

Short grammar explainers followed by exercises (issue #42). First one:
**Konjunktiv II** (`de/konjunktiv_ii.json` + `de/konjunktiv_ii.html`).

Each explainer is a grammar *topic* in the **Grammar hub** (issue #104): one
Grammar card on the phone's home screen opens the active language's topics,
grouped by level (A1, A2, B1, B2) and, within a level, by group, with
progress per topic and per level. A level without topics says "Coming soon".

Principle from the roadmap: understand, then practise, then recall. The page
explains and lets you experiment; the exercises make you produce the forms;
the answers go into the same review schedule as everything else, so the
exercises come back in the daily plan.

## Where things show up

| What | Where |
|---|---|
| Grammar hub | Phone: home screen → 💡 **Grammar** → `/app/#grammar`. API: `GET /grammar?language=de`. |
| Explainer page | Phone: hub → topic → `/app/explainers/<slug>` (its back link returns to the hub). PC: Streamlit **Explainers** page (embeds the same HTML file). |
| Exercises | Phone: the page's **Practise** button → `/app/#practice=<slug>`: a set of 8, due ones first, then new ones. |
| Reviews | After the first answer, each exercise is a `vocab_items` row (`source = explainer:<slug>`) and comes back in `/queue`, the Practice page and the CLI with the same drill. |

API: `GET /grammar?language=de`, `GET /explainers[?language=de]`,
`GET /explainers/{slug}/exercises?n=8`,
`POST /explainers/{slug}/answers` (see `german_pipeline/api.py`).

## Adding an explainer

No code changes are needed: drop a JSON and an HTML file into the folder
of the topic's language (`de/`, `fr/`, named by the language code in
`german_pipeline/languages/`). Every `<language>/*.json` file is loaded.

1. **Write `<language>/<name>.json`:**

   ```json
   {
     "slug": "dativ-praepositionen",
     "title": "Dativ prepositions",
     "language": "de",
     "level": "A2",
     "group": "Nouns and articles",
     "order": 20,
     "summary": "One line for the list.",
     "page": "dativ_praepositionen.html",
     "instructions": {
       "form": "Shown with every typed exercise.",
       "choice": "Shown with every choice exercise."
     },
     "rules": {
       "mit": "The rule a wrong answer explains, kindly and in one or two sentences."
     },
     "exercises": [
       {"id": "f-mit-dem-bus", "kind": "form", "de": "Ich fahre {mit} {dem} Bus.",
        "en": "I go by bus.", "hint": "mit + Bus", "rule": "mit"},
       {"id": "c-mit-dem-bus", "kind": "choice", "de": "Ich fahre mit dem Bus.",
        "wrong": "Ich fahre mit den Bus.", "en": "I go by bus.", "hint": "mit", "rule": "mit"}
     ]
   }
   ```

   * `form`: the words in `{braces}` become gaps; they are typed in one field,
     in any order, each graded like a cloze word (small typos and ae/oe/ue/ss
     accepted, endings exact). Drill type `grammar_form` (XP ×1.5).
   * `choice`: `de` is the natural sentence, `wrong` the other option; the
     prompt shows `en` and the `hint`. Drill type `grammar_choice` (XP ×1).
   * `id` is the exercise's identity in the DB (`vocab_items.lemma`): never
     reuse or rename one that may have been answered. `de` must be unique in
     the file too (rows are matched by sentence).
   * Feedback wording is non-punitive: explain the rule, never scold.
   * `language` is optional: it must match the folder, which decides.
   * `level` is one of `A1`, `A2`, `B1`, `B2`. `group` is the topic's group
     in the hub; these come first, in this order: *Nouns and articles*,
     *Verbs*, *Building sentences*, *Describing things*. Other groups follow
     alphabetically. `order` sorts topics within a group (lowest first).
   * `slug` is the page URL (`/app/explainers/<slug>`) and the exercises'
     `source` (`explainer:<slug>`): unique across all languages, and never
     changed once exercises were answered (their progress hangs on it).

2. **Write `<language>/<name>.html`**, a self-contained page (copy
   `de/konjunktiv_ii.html` for the look and the theme handling). Keep:
   * the `phone-only` back link to the hub (`../#grammar`) and the Practise
     button linking to `../#practice=<slug>` (hidden when Streamlit embeds
     the page, which sets `data-embed` on `<html>`);
   * no external files apart from the Google Fonts already used.

3. Run `python -m pytest -q tests/test_explainers.py`: it checks every
   explainer file (unique ids and sentences, rules exist, gaps parse, the
   page exists, level and group set, folder = language).

Nothing is written to the database until an exercise is answered, so adding
or changing an explainer needs no migration.
