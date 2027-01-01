"""A learner must never meet a character before the roadmap has taught it."""
from __future__ import annotations

import unicodedata
from typing import Any, Dict, Iterator, List, Mapping

import pytest

from bhasa.engine import morphology, packs

PACK_IDS = [path.parent.name for path in packs.discover_packs()]


def _pack(pack_id: str) -> Dict[str, Any]:
    return packs.load_pack(packs.PACKS_DIR / pack_id / "pack.yaml")


def _chars(text: str) -> set[str]:
    """Letters and marks of the target script; Latin, digits and punctuation are ignored."""
    return {
        ch
        for ch in unicodedata.normalize("NFC", text)
        if unicodedata.category(ch)[0] in "LM" and not unicodedata.name(ch, "").startswith("LATIN")
    }


def _units(pack: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    for stage in pack["roadmap"]:
        yield from stage["units"]


def _texts(pack: Mapping[str, Any], item: Mapping[str, Any]) -> List[str]:
    """Everything in a non-script item that the learner has to read."""
    p = item["payload"]
    texts = list(p.get("accepted") or [])
    texts += [p[k] for k in ("written", "lemma", "prompt", "title", "text") if p.get(k)]
    texts += [d["text"] for d in p.get("distractors") or []]
    texts += [t["surface"] for t in p.get("tokens") or []]
    texts += [a for q in p.get("questions") or [] for a in q["accepted"]]
    if item["kind"] == "morphology":
        rules = pack["morphology_rules"][p["paradigm"]]
        texts += [
            morphology.inflect(p["lemma"], p["reading"], p["paradigm"], rules, form).surface
            for form in p["forms"]
        ]
    return texts


def _untaught(pack: Mapping[str, Any], item_ids: List[str]) -> List[str]:
    """Walk items in order and report every character used before a script item teaches it."""
    items = {i["item_id"]: i for i in pack["items"]}
    taught: set[str] = set()
    problems: List[str] = []
    for item_id in item_ids:
        item = items[item_id]
        if item["kind"] in ("script", "radical"):
            taught |= _chars(item["payload"]["glyph"])
            continue
        missing = set().union(*(_chars(t) for t in _texts(pack, item))) - taught
        if missing:
            problems.append(f"{item_id}: {''.join(sorted(missing))}")
    return problems


@pytest.mark.parametrize("pack_id", PACK_IDS)
def test_nothing_is_read_before_it_is_taught(pack_id):
    pack = _pack(pack_id)
    order = [iid for unit in _units(pack) for iid in unit["item_ids"]]
    assert _untaught(pack, order) == []


@pytest.mark.parametrize("pack_id", PACK_IDS)
def test_script_examples_are_readable_by_the_end_of_their_unit(pack_id):
    pack = _pack(pack_id)
    items = {i["item_id"]: i for i in pack["items"]}
    taught: set[str] = set()
    problems: List[str] = []
    for unit in _units(pack):
        scripts = [items[i] for i in unit["item_ids"] if items[i]["kind"] in ("script", "radical")]
        for item in scripts:
            taught |= _chars(item["payload"]["glyph"])
        for item in scripts:
            if item["kind"] != "script":
                continue
            p = item["payload"]
            assert p["phonetic_hint"] and p["reading"] and p["accepted"] and p["strokes"], item["item_id"]
            missing = _chars(p["example"]) - taught
            if missing:
                problems.append(f"{item['item_id']}: {''.join(sorted(missing))}")
    assert problems == []


@pytest.mark.parametrize("pack_id", PACK_IDS)
def test_each_character_is_introduced_once_and_items_follow_the_roadmap(pack_id):
    pack = _pack(pack_id)
    glyphs = [i["payload"]["glyph"] for i in pack["items"] if i["kind"] in ("script", "radical")]
    assert len(glyphs) == len(set(glyphs))
    # The offline engine introduces new cards in file order, so file order is teaching order.
    order = [iid for unit in _units(pack) for iid in unit["item_ids"]]
    assert order == [i["item_id"] for i in pack["items"]]


@pytest.mark.parametrize("pack_id", PACK_IDS)
def test_first_lesson_needs_no_earlier_study(pack_id):
    pack = _pack(pack_id)
    first = pack["lessons"][0]
    assert first["kind"] == "lesson"
    assert _untaught(pack, first["item_ids"]) == []


def test_japanese_stages_introduce_one_writing_system_at_a_time():
    pack = _pack("ja")
    items = {i["item_id"]: i for i in pack["items"]}

    def scripts_introduced(stage):
        return {
            unicodedata.name(ch).split()[0].split("-")[0]
            for unit in stage["units"]
            for iid in unit["item_ids"]
            if items[iid]["kind"] in ("script", "radical")
            for ch in items[iid]["payload"]["glyph"]
        }

    assert [scripts_introduced(s) for s in pack["roadmap"]] == [
        {"HIRAGANA"},
        set(),
        {"KATAKANA"},
        {"CJK"},
        {"CJK"},
    ]
