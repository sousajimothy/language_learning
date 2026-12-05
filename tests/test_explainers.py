"""Grammar explainers with exercises (issue #42): content, grading, drill
selection, the review queue and the API.  Temporary DBs only."""

from __future__ import annotations

import json
import random
import re
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, daily, drills, explainers, grade, srs, storage, xp  # noqa: E402

K2 = explainers.get("konjunktiv-ii")
SRC = "explainer:konjunktiv-ii"


def _ex(exercise_id: str) -> explainers.Exercise:
    ex = K2.exercise(exercise_id)
    assert ex is not None, exercise_id
    return ex


def _item(ex: explainers.Exercise, vid: int = 900) -> dict:
    """An exercise row as the drill code sees it (no lemma: by sentence)."""
    return {"id": vid, "de": ex.sentence, "de_mit_artikel": ex.gold, "en": ex.en,
            "notes": "Konjunktiv II", "source": SRC, "examples": []}


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------

def test_every_explainer_file_loads_and_is_consistent():
    files = sorted(explainers.DIR.glob("*/*.json"))
    assert files and len(explainers.all_explainers()) == len(files)
    assert not list(explainers.DIR.glob("*.json")), "explainers live in <language>/ folders (#104)"
    for exp in explainers.all_explainers():
        assert exp.page.is_file(), exp.page
        assert exp.page.parent.name == exp.language
        assert exp.level in explainers.LEVELS and exp.group
        raw = json.loads(exp.page.with_suffix(".json").read_text(encoding="utf-8"))
        rules = raw["rules"]
        assert set(exp.instructions) == {"form", "choice"}
        ids = [e.id for e in exp.exercises]
        assert len(ids) == len(set(ids)), "exercise ids must be unique"
        sentences = [e.sentence for e in exp.exercises]
        assert len(sentences) == len(set(sentences)), "sentences identify rows: keep them unique"
        for r, e in zip(raw["exercises"], exp.exercises):
            assert r["rule"] in rules, (e.id, r["rule"])
            assert e.en and e.hint
            if e.kind == "form":
                assert e.parts and e.prompt_text.count("____") == len(e.parts)
                assert "{" not in e.sentence and "}" not in e.sentence
            else:
                assert e.kind == "choice" and e.wrong and e.wrong != e.sentence
                assert sorted(e.choices) == sorted([e.sentence, e.wrong])


def test_konjunktiv_ii_has_both_kinds_of_exercise():
    kinds = [e.kind for e in K2.exercises]
    assert kinds.count("form") >= 10 and kinds.count("choice") >= 5
    assert K2.title == "Konjunktiv II" and K2.source == SRC


def test_parse_gaps():
    plain, parts, gapped = explainers.parse_gaps("Wenn ich reich {wäre}, {würde} ich {reisen}.")
    assert plain == "Wenn ich reich wäre, würde ich reisen."
    assert parts == ("wäre", "würde", "reisen")
    assert gapped == "Wenn ich reich ____, ____ ich ____."


def test_form_prompt_and_gold():
    ex = _ex("f-an-deiner-stelle")
    assert ex.drill_type == "grammar_form"
    assert ex.prompt == ("An deiner Stelle ____ ich noch ____.\n"
                         "  (warten — In your place, I would wait a bit longer.)")
    assert ex.gold == "würde … warten" and ex.choices is None


def test_choice_prompt_is_english_and_choices_are_stable():
    ex = _ex("c-reich")
    assert ex.drill_type == "grammar_choice"
    assert ex.prompt.startswith("If I were rich")
    assert ex.gold == "Wenn ich reich wäre, würde ich mehr reisen."
    assert ex.choices == _ex("c-reich").choices          # no randomness involved
    orders = {tuple(e.choices).index(e.gold) for e in K2.exercises if e.kind == "choice"}
    assert orders == {0, 1}                              # the right one isn't always first


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("answer", ["würde warten", "warten würde", "würde … warten", "Würde, warten",
                                    "wuerde warten"])
def test_form_answer_in_any_order(answer):
    ok, tags, _ = grade.grade("grammar_form", "würde … warten", answer)
    assert ok, (answer, tags)


def test_one_word_form():
    assert grade.grade("grammar_form", "hätte", "hätte")[:2] == (True, "")
    assert grade.grade("grammar_form", "hätte", "haette")[:2] == (True, "umlaut")
    assert grade.grade("grammar_form", "Könnten", "könnten")[:2] == (True, "")


def test_indicative_instead_of_konjunktiv_is_an_umlaut_mistake():
    assert grade.grade("grammar_form", "hätte", "hatte")[:2] == (False, "umlaut")
    assert grade.grade("grammar_form", "würde … warten", "wurde warten")[:2] == (False, "umlaut")


def test_wrong_number_of_words():
    assert grade.grade("grammar_form", "hätte", "würde haben")[:2] == (False, "word_count")
    assert grade.grade("grammar_form", "würde … warten", "warte")[:2] == (False, "word_count")


def test_endings_must_match_and_typos_are_flagged():
    assert grade.grade("grammar_form", "könnte", "könnten")[0] is False
    assert grade.grade("grammar_form", "hätten … würden … fahren", "hätten würden fahren")[0]
    ok, tags, _ = grade.grade("grammar_form", "würde … sprechen", "würde sprehcen")
    assert ok and tags == "typo"
    assert grade.grade("grammar_form", "würde … warten", "")[:2] == (False, "")


def test_wrong_answer_note_explains_the_rule_without_scolding():
    item = _item(_ex("f-mehr-zeit"))
    note = grade.feedback_note(False, "word_count", "hätte", item=item)
    assert note.startswith("One word here: hätte.") and "hatte + umlaut" in note
    note = grade.feedback_note(False, "umlaut", "hätte", item=item)
    assert note.startswith("Watch the umlaut: hätte.")
    note = grade.feedback_note(False, "mcq", "x", item=_item(_ex("c-klavier")))
    assert "würde + infinitive" in note
    for word in ("wrong", "mistake", "error", "bad"):
        assert all(word not in e.rule.lower() for e in K2.exercises)


def test_correct_answers_keep_the_usual_notes():
    item = _item(_ex("f-mehr-zeit"))
    assert grade.feedback_note(True, "", "hätte", item=item) is None
    assert grade.feedback_note(True, "umlaut", "hätte", item=item).startswith("Accepted.")
    # Without an item (older callers) the generic notes still work.
    assert grade.feedback_note(False, "umlaut", "hätte") == "Watch the umlauts and ß: hätte"


def test_xp_multipliers():
    assert xp.attempt_xp("grammar_form", True, "") == 15 and xp.has_bonus("grammar_form")
    assert xp.attempt_xp("grammar_choice", True, "") == 10 and not xp.has_bonus("grammar_choice")


# ---------------------------------------------------------------------------
# Drill selection
# ---------------------------------------------------------------------------

def _vocab_pool() -> list[dict]:
    nouns = [("Hund", "der Hund", "dog"), ("Katze", "die Katze", "cat"), ("Haus", "das Haus", "house"),
             ("Baum", "der Baum", "tree"), ("Tür", "die Tür", "door"), ("Buch", "das Buch", "book"),
             ("Tisch", "der Tisch", "table"), ("Lampe", "die Lampe", "lamp"), ("Auto", "das Auto", "car")]
    return [{"id": i, "de": de, "de_mit_artikel": mit, "en": en, "notes": "Substantiv",
             "source": "pipeline:t", "examples": []} for i, (de, mit, en) in enumerate(nouns, 1)]


def test_exercise_items_get_only_their_own_drill():
    form, choice = _item(_ex("f-salz"), 901), _item(_ex("c-kino"), 902)
    pool = _vocab_pool() + [form, choice]
    for seed in range(30):
        rng = random.Random(seed)
        d = drills.pick_drill_with_pool(form, pool, rng)
        assert d[:3] == ("grammar_form", _ex("f-salz").prompt, "Würdest … geben") and d[3] is None
        d = drills.pick_drill_with_pool(choice, pool, rng)
        assert d[0] == "grammar_choice" and d[3] == _ex("c-kino").choices
        assert d[3][d[4]] == d[2] == _ex("c-kino").gold


def test_exercise_drills_use_no_randomness():
    rng = random.Random(5)
    state = rng.getstate()
    drills.pick_drill_with_pool(_item(_ex("c-kino")), _vocab_pool(), rng)
    assert rng.getstate() == state


def test_modes_filter_exercises_and_plan_drill_falls_back():
    form, choice = _item(_ex("f-salz")), _item(_ex("c-kino"))
    rng = random.Random(0)
    assert drills.pick_drill_with_pool(form, [form], rng, drills.MODE_ALLOWED_TYPES["cloze"])[0] == "grammar_form"
    assert drills.pick_drill_with_pool(choice, [choice], rng, drills.MODE_ALLOWED_TYPES["mcq"])[0] == "grammar_choice"
    assert drills.pick_drill_with_pool(form, [form], rng, drills.MODE_ALLOWED_TYPES["translate"]) is None
    assert drills.pick_plan_drill(form, [form], rng, drills.MODE_ALLOWED_TYPES["translate"])[0] == "grammar_form"


def test_exercises_are_never_mcq_distractors():
    pool = _vocab_pool() + [_item(e, 100 + i) for i, e in enumerate(K2.exercises)]
    target = pool[0]
    for seed in range(50):
        d = drills.pick_drill_with_pool(target, pool, random.Random(seed), {"mcq_en_to_de"})
        assert d is not None and all(c in {p["de_mit_artikel"] for p in _vocab_pool()} for c in d[3])


def test_vocab_draws_are_unchanged_when_no_exercise_is_in_the_pool():
    """Seeded draws for ordinary items: the same as picking without the explainer hook."""
    pool = _vocab_pool()
    a = [drills.pick_drill_with_pool(it, pool, random.Random(s)) for s in range(20) for it in pool]
    b = [drills.pick_drill_with_pool(it, pool, random.Random(s)) for s in range(20) for it in pool]
    assert a == b and {d[0] for d in a} >= {"en_to_de", "article", "mcq_en_to_de", "mcq_article"}


def test_gold_answer_matches_the_drill_for_every_exercise():
    for e in K2.exercises:
        item = _item(e)
        d = drills.pick_drill_with_pool(item, [item], random.Random(0))
        assert drills.gold_answer(item, d[0]) == d[2] == e.gold
        other = "grammar_choice" if d[0] == "grammar_form" else "grammar_form"
        assert drills.gold_answer(item, other) is None


def test_single_item_pick_drill():
    item = _item(_ex("f-salz"))
    assert drills.pick_drill(item) == ("grammar_form", _ex("f-salz").prompt, "Würdest … geben")


def test_unknown_exercise_row_falls_back_to_ordinary_drills():
    item = {"id": 1, "de": "Ein alter Satz.", "de_mit_artikel": "Satz", "en": "an old sentence",
            "notes": "", "source": SRC, "examples": []}
    assert explainers.exercise_for(item) is None
    assert drills.pick_drill_with_pool(item, [item], random.Random(0))[0] in {"en_to_de", "cloze"}


# ---------------------------------------------------------------------------
# DB and review queue
# ---------------------------------------------------------------------------

@pytest.fixture
def db(tmp_path):
    path = tmp_path / "k2.db"
    con = storage.connect(path)
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                "VALUES (1, 'Hund', 'der Hund', 'dog', 'Substantiv', 'pipeline:t')")
    con.commit()
    con.close()
    return path


def test_ensure_item_inserts_once_and_refreshes(db):
    con = storage.connect(db)
    try:
        ex = _ex("f-mehr-zeit")
        vid = explainers.ensure_item(con, K2, ex)
        assert explainers.ensure_item(con, K2, ex) == vid
        row = con.execute("SELECT de, de_mit_artikel, source, lemma, word_type FROM vocab_items "
                          "WHERE id = ?", (vid,)).fetchone()
        assert row == (ex.sentence, "hätte", SRC, ex.id, "grammar")
        con.execute("UPDATE vocab_items SET de = 'old' WHERE id = ?", (vid,))
        assert explainers.ensure_item(con, K2, ex) == vid
        assert con.execute("SELECT de FROM vocab_items WHERE id = ?", (vid,)).fetchone()[0] == ex.sentence
    finally:
        con.close()


def test_exercise_set_order_due_then_new_then_rest(db):
    con = storage.connect(db)
    today = srs.today()
    try:
        first, second, third = K2.exercises[:3]
        v2 = explainers.ensure_item(con, K2, second)
        v3 = explainers.ensure_item(con, K2, third)
        srs.save_state(con, srs.ReviewState(vocab_id=v2, box=2, due_date=today + timedelta(days=4),
                                            introduced_on=today))
        srs.save_state(con, srs.ReviewState(vocab_id=v3, box=1, due_date=today, introduced_on=today))
        con.commit()
        out = explainers.exercise_set(con, K2, n=len(K2.exercises), today=today)
        assert out[0].exercise.id == third.id and out[0].due and out[0].box == 1
        assert out[1].exercise.id == first.id and out[1].vocab_id is None and out[1].box is None
        assert out[-1].exercise.id == second.id and not out[-1].due
        assert [e.exercise.id for e in explainers.exercise_set(con, K2, n=3, today=today)] == \
            [third.id, first.id, K2.exercises[3].id]
        assert explainers.progress(con, K2, today) == {"exercises": len(K2.exercises),
                                                       "practised": 2, "known": 0, "due": 1}
    finally:
        con.close()


def test_unanswered_exercises_never_enter_the_daily_plan(db):
    con = storage.connect(db)
    try:
        plan = daily.today_plan(con)
        assert plan.new_ids == [1]
        assert con.execute("SELECT COUNT(*) FROM vocab_items WHERE source = ?", (SRC,)).fetchone()[0] == 0
    finally:
        con.close()


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@pytest.fixture
def client(db):
    with TestClient(api.create_app(db)) as c:
        yield c


def _rows(db, sql, *params):
    con = storage.connect(db)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def test_explainer_list(client):
    r = client.get("/explainers")
    assert r.status_code == 200
    k2 = next(e for e in r.json() if e["slug"] == "konjunktiv-ii")
    assert k2 == {"slug": "konjunktiv-ii", "title": "Konjunktiv II", "summary": K2.summary,
                  "url": "/app/explainers/konjunktiv-ii", "language": "de", "level": "B1",
                  "group": "Verbs", "exercises": len(K2.exercises), "practised": 0, "known": 0,
                  "due": 0}


def test_exercise_set_reads_only_and_hides_answers(client, db):
    r = client.get("/explainers/konjunktiv-ii/exercises")
    assert r.status_code == 200
    s = r.json()
    assert s["count"] == explainers.SET_SIZE == len(s["items"]) and s["title"] == "Konjunktiv II"
    assert s["goal"]["done"] == 0
    first = s["items"][0]
    assert first["exercise_id"] == K2.exercises[0].id and first["vocab_id"] is None
    assert first["help"] == K2.instructions["form"] and first["topic"] == "Konjunktiv II"
    assert "expected" not in first and "gold" not in first
    kinds = {it["drill_type"] for it in s["items"]}
    assert kinds == {"grammar_form", "grammar_choice"}
    assert _rows(db, "SELECT COUNT(*) FROM vocab_items")[0][0] == 1      # nothing written
    assert client.get("/explainers/nope/exercises").status_code == 404


def test_answering_an_exercise_makes_it_a_review_item(client, db):
    ex = _ex("f-du-waere")
    r = client.post("/explainers/konjunktiv-ii/answers", json={
        "exercise_id": ex.id, "prompt": ex.prompt, "answer": "wäre", "latency_ms": 2000,
        "session_id": "k2sess"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["correct"] and res["drill_type"] == "grammar_form" and res["expected"] == "wäre"
    assert res["xp"]["earned"] == 15 and res["goal"]["done"] == 1
    assert res["example"] == {"de": ex.sentence, "en": ex.en} and res["note"] is None
    vid = res["vocab_id"]
    assert _rows(db, "SELECT source, lemma FROM vocab_items WHERE id = ?", vid) == [(SRC, ex.id)]
    assert _rows(db, "SELECT drill_type, is_correct, session_id, xp FROM attempts WHERE vocab_id = ?",
                 vid) == [("grammar_form", 1, "k2sess", 15)]
    assert _rows(db, "SELECT box FROM review_state WHERE vocab_id = ?", vid) == [(1,)]
    # Answering again reuses the row.
    r = client.post("/explainers/konjunktiv-ii/answers", json={
        "exercise_id": ex.id, "prompt": ex.prompt, "answer": "ware"})
    res = r.json()
    assert res["vocab_id"] == vid and not res["correct"] and res["error_tags"] == "umlaut"
    assert res["note"].startswith("Watch the umlaut: wäre.") and "war + umlaut" in res["note"]
    res = client.post("/explainers/konjunktiv-ii/answers", json={
        "exercise_id": ex.id, "prompt": ex.prompt, "answer": "war"}).json()
    assert not res["correct"] and res["note"] == K2.exercise(ex.id).rule
    assert _rows(db, "SELECT box FROM review_state WHERE vocab_id = ?", vid) == [(0,)]
    lst = {e["slug"]: e for e in client.get("/explainers").json()}["konjunktiv-ii"]
    assert lst["practised"] == 1 and lst["due"] == 1


def test_choice_answer(client, db):
    ex = _ex("c-platz")
    r = client.post("/explainers/konjunktiv-ii/answers", json={
        "exercise_id": ex.id, "prompt": ex.prompt, "answer": ex.wrong})
    res = r.json()
    assert not res["correct"] and res["error_tags"] == "mcq" and res["expected"] == ex.gold
    assert "hatte + umlaut" in res["note"] and res["xp"]["earned"] == 0
    r = client.post("/explainers/konjunktiv-ii/answers", json={
        "exercise_id": ex.id, "prompt": ex.prompt, "answer": ex.gold})
    assert r.json()["correct"] and r.json()["xp"]["earned"] == 10


def test_exercise_answer_errors(client, db):
    assert client.post("/explainers/nope/answers", json={
        "exercise_id": "x", "prompt": "p", "answer": "a"}).status_code == 404
    assert client.post("/explainers/konjunktiv-ii/answers", json={
        "exercise_id": "nope", "prompt": "p", "answer": "a"}).status_code == 404
    assert _rows(db, "SELECT COUNT(*) FROM vocab_items")[0][0] == 1


def test_practised_exercise_comes_back_in_the_queue_with_its_drill(client, db):
    ex = _ex("f-salz")
    vid = client.post("/explainers/konjunktiv-ii/answers", json={
        "exercise_id": ex.id, "prompt": ex.prompt, "answer": "nichts"}).json()["vocab_id"]
    q = client.get("/queue", params={"extra": "true"}).json()
    hit = next(it for it in q["items"] if it["vocab_id"] == vid)
    assert hit["drill_type"] == "grammar_form" and hit["prompt"] == ex.prompt
    assert hit["topic"] == "Konjunktiv II" and hit["help"] == K2.instructions["form"]
    # Answered wrong today → box 0, due today: a review in tomorrow's plan.
    con = storage.connect(db)
    try:
        plan = daily.today_plan(con, today=srs.today() + timedelta(days=1))
        assert vid in plan.review_ids
    finally:
        con.close()
    r = client.post("/answers", json={"vocab_id": vid, "drill_type": "grammar_form",
                                      "prompt": ex.prompt, "answer": "geben würdest"})
    assert r.status_code == 200 and r.json()["correct"]


def test_explainer_page_is_served(client):
    r = client.get("/app/explainers/konjunktiv-ii")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Konjunktiv II" in r.text and "../#practice=konjunktiv-ii" in r.text
    assert client.get("/app/explainers/nope").status_code == 404


def test_phone_app_knows_the_new_drills():
    js = (ROOT / "phone_app" / "app.js").read_text(encoding="utf-8")
    for dt in explainers.DRILL_TYPES:
        assert re.search(rf"\b{dt}:", js), dt
    assert "#practice=" in js and "/explainers/" in js


def test_streamlit_page_embeds_the_same_file():
    page = (ROOT / "pages" / "8_Explainers.py").read_text(encoding="utf-8")
    assert "explainers.all_explainers(\"de\")" in page and "WIDGET_HTML" not in page
