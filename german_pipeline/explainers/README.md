# Explainers

Short grammar explainers followed by exercises (issue #42). First one:
**Konjunktiv II** (`konjunktiv_ii.json` + `konjunktiv_ii.html`).

Principle from the roadmap: understand, then practise, then recall. The page
explains and lets you experiment; the exercises make you produce the forms;
the answers go into the same review schedule as everything else, so the
exercises come back in the daily plan.

## Where things show up

| What | Where |
|---|---|
| Explainer page | Phone: home screen → 💡 link → `/app/explainers/<slug>`. PC: Streamlit **Explainers** page (embeds the same HTML file). |
| Exercises | Phone: the page's **Practise** button → `/app/#practice=<slug>`: a set of 8, due ones first, then new ones. |
| Reviews | After the first answer, each exercise is a `vocab_items` row (`source = explainer:<slug>`) and comes back in `/queue`, the Practice page and the CLI with the same drill. |

API: `GET /explainers`, `GET /explainers/{slug}/exercises?n=8`,
`POST /explainers/{slug}/answers` (see `german_pipeline/api.py`).

## Adding an explainer

No code changes are needed; every `*.json` file in this folder is loaded.

1. **Write `<name>.json`:**

   ```json
   {
     "slug": "dativ-praepositionen",
     "title": "Dativ prepositions",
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

2. **Write `<name>.html`**, a self-contained page (copy `konjunktiv_ii.html`
   for the look and the theme handling). Keep:
   * the `phone-only` back link and the Practise button linking to
     `../#practice=<slug>` (hidden when Streamlit embeds the page, which sets
     `data-embed` on `<html>`);
   * no external files apart from the Google Fonts already used.

3. Run `python -m pytest -q tests/test_explainers.py`: it checks every
   explainer file (unique ids and sentences, rules exist, gaps parse, the
   page exists).

Nothing is written to the database until an exercise is answered, so adding
or changing an explainer needs no migration.
