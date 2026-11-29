"""Tests for the word-trees lookup and the AI Agent tool (issue #43)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import agent, word_trees

DATA = {
    "trees": [
        {"id": "stehen", "verb": "stehen", "en": "to stand", "forms": "steht · stand · hat gestanden",
         "branches": [
             {"word": "verstehen", "prefix": "ver", "cue": "fully → grasp", "type": "insep",
              "en": "to understand", "level": "A1", "perf": "hat verstanden",
              "logic": "ver- intensifies", "ex": {"de": "{Verstehst} du mich?", "en": "Do you understand me?"}},
             {"word": "entstehen", "prefix": "ent", "cue": "out of nothing", "type": "insep",
              "en": "to arise", "level": "B1", "logic": "ent- = coming into being"},
             {"word": "überstehen", "prefix": "über", "cue": "get through", "type": "insep",
              "en": "to survive", "level": "B2"},
         ]},
        {"id": "halten", "verb": "halten", "en": "to hold",
         "branches": [
             {"word": "verhalten", "prefix": "ver", "cue": "hold yourself", "type": "insep",
              "refl": True, "en": "to behave", "level": "B1"},
             {"word": "enthalten", "prefix": "ent", "cue": "hold inside", "type": "insep",
              "en": "to contain", "level": "B1", "logic": "ent- + hold"},
         ]},
    ],
    "prefixes": {
        "ent": {"type": "insep", "senses": ["away from", "coming into being"], "tip": "entstehen"},
        "ver": {"type": "insep", "senses": ["wrong", "intensifies"], "tip": "verstehen"},
        "über": {"type": "both", "senses": ["over"], "tip": "überlegen"},
        "auf": {"type": "sep", "senses": ["up"], "tip": "aufstehen"},
    },
}


def test_root_lookup_returns_tree():
    r = word_trees.lookup("stehen", data=DATA)
    assert r["found"] and r["kind"] == "root"
    assert r["en"] == "to stand"
    assert [b["word"] for b in r["branches"]] == ["verstehen", "entstehen", "überstehen"]
    assert r["branches"][0]["type"] == "inseparable"


@pytest.mark.parametrize("q", ["ent", "ent-", "-ent", " ENT "])
def test_prefix_lookup_lists_verbs_across_trees(q):
    r = word_trees.lookup(q, data=DATA)
    assert r["kind"] == "prefix" and r["prefix"] == "ent"
    assert r["senses"] == ["away from", "coming into being"]
    assert [(v["word"], v["root"]) for v in r["verbs"]] == [("entstehen", "stehen"),
                                                             ("enthalten", "halten")]
    assert r["verbs"][0]["logic"] == "ent- = coming into being"


@pytest.mark.parametrize("q", ["über", "ueber", "uber", "Über-"])
def test_umlaut_prefix_spellings(q):
    r = word_trees.lookup(q, data=DATA)
    assert r["kind"] == "prefix" and r["prefix"] == "über"
    assert r["type"] == "separable or inseparable"


def test_word_lookup_with_example_without_braces_and_prefix_info():
    r = word_trees.lookup("verstehen", data=DATA)
    assert r["kind"] == "word" and r["root"] == "stehen"
    assert r["perfekt"] == "hat verstanden"
    assert r["example"] == {"de": "Verstehst du mich?", "en": "Do you understand me?"}
    assert r["prefix_info"]["senses"] == ["wrong", "intensifies"]
    assert r["same_root"] == ["entstehen", "überstehen"]


def test_reflexive_word_matches_with_or_without_sich():
    for q in ("verhalten", "sich verhalten"):
        r = word_trees.lookup(q, data=DATA)
        assert r["kind"] == "word" and r["word"] == "sich verhalten"


def test_explicit_kind_and_not_found():
    assert word_trees.lookup("ver", kind="root", data=DATA)["found"] is False
    miss = word_trees.lookup("laufen", data=DATA)
    assert miss["found"] is False
    assert miss["roots"] == ["stehen", "halten"]
    assert miss["prefixes"] == sorted(DATA["prefixes"])
    with pytest.raises(ValueError):
        word_trees.lookup("x", kind="bogus", data=DATA)


def test_agent_tool_is_registered_and_dispatches(monkeypatch):
    names = [t["function"]["name"] for t in agent.TOOLS_SCHEMA]
    assert "lookup_word_tree" in names
    schema = next(t for t in agent.TOOLS_SCHEMA if t["function"]["name"] == "lookup_word_tree")
    assert schema["function"]["parameters"]["required"] == ["query", "kind"]
    assert "lookup_word_tree" in agent.SYSTEM_PROMPT

    monkeypatch.setattr(word_trees, "load_data", lambda *a, **k: DATA)
    result = agent._dispatch_tool_call(None, "lookup_word_tree", {"query": "ent-", "kind": "auto"})
    assert result["kind"] == "prefix"
    json.dumps(result, ensure_ascii=False)                # serialisable for the chat loop


def test_agent_tool_reports_missing_node(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("node is required")
    monkeypatch.setattr(word_trees, "load_data", boom)
    r = agent._dispatch_tool_call(None, "lookup_word_tree", {"query": "ent", "kind": "auto"})
    assert "node is required" in r["error"]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_real_data_js():
    data = word_trees.load_data()
    assert len(data["trees"]) >= 18 and "ent" in data["prefixes"]
    r = word_trees.lookup("ent-")
    assert r["kind"] == "prefix" and any(v["word"] == "entstehen" for v in r["verbs"])
    assert word_trees.lookup("stellen")["kind"] == "root"
    assert word_trees.load_data() is data                 # cached while the file is unchanged
