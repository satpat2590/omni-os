"""Offline tests for Bhasa language pack validation and declarative morphology."""
from __future__ import annotations

import copy
import json
import shutil
import wave
from pathlib import Path

import pytest

from bhasa.engine import morphology, packs

PACKS_DIR = packs.PACKS_DIR


def test_shipped_ja_and_hi_packs_validate_cleanly():
    loaded = packs.load_all_packs(PACKS_DIR)
    by_id = {p["pack_id"]: p for p in loaded}
    assert set(by_id.keys()) == {"hi", "ja"}

    ja = by_id["ja"]
    assert ja["locale"] == "ja"
    assert ja["levels"] == ["n5", "n4"]
    assert set(ja["scripts"]) == {"hiragana", "katakana", "kanji"}
    assert ja["content_hash"].startswith("sha256:")
    assert ja["content_hash"] == packs.compute_content_hash(ja)
    assert len(ja["items"]) >= 25
    assert {i["kind"] for i in ja["items"]} == set(packs.VALID_KINDS)

    hi = by_id["hi"]
    assert hi["locale"] == "hi"
    assert hi["levels"] == ["a1", "a2"]
    assert hi["scripts"] == ["devanagari"]
    assert hi["content_hash"].startswith("sha256:")
    assert hi["content_hash"] == packs.compute_content_hash(hi)
    assert len(hi["items"]) >= 18
    assert {"script", "vocab", "morphology", "cloze", "passage", "audio"}.issubset(
        {i["kind"] for i in hi["items"]}
    )

    # Both shipped languages carry language metadata and full roadmaps covering every item.
    for lang_id, expected_name, expected_native in (("ja", "Japanese", "日本語"), ("hi", "Hindi", "हिन्दी")):
        pack = by_id[lang_id]
        assert pack["language"]["name"] == expected_name
        assert pack["language"]["native_name"] == expected_native
        roadmap = pack["roadmap"]
        stage_levels = [stage["level"] for stage in roadmap]
        assert set(stage_levels) == set(pack["levels"])
        assert stage_levels == sorted(stage_levels, key=pack["levels"].index)
        roadmap_items = {
            iid
            for stage in roadmap
            for unit in stage["units"]
            for iid in unit["item_ids"]
        }
        all_items = {i["item_id"] for i in pack["items"]}
        assert roadmap_items == all_items, f"{lang_id} roadmap missed items: {all_items - roadmap_items}"


def test_pack_roadmap_validation_rejects_unknown_items_and_bad_levels():
    ja = packs.load_pack(PACKS_DIR / "ja" / "pack.yaml")

    bad_level = copy.deepcopy(ja)
    bad_level["roadmap"][0]["level"] = "c2"
    assert any("roadmap[0].level" in e for e in packs.validate_pack(bad_level))

    bad_item = copy.deepcopy(ja)
    bad_item["roadmap"][0]["units"][0]["item_ids"].append("missing.item")
    assert any("unknown item_id 'missing.item'" in e for e in packs.validate_pack(bad_item))

    bad_dup_unit = copy.deepcopy(ja)
    bad_dup_unit["roadmap"][1]["units"][0]["unit_id"] = bad_dup_unit["roadmap"][0]["units"][0]["unit_id"]
    assert any("duplicate unit_id" in e for e in packs.validate_pack(bad_dup_unit))


def test_pack_validation_rejects_invalid_shapes():
    ja = packs.load_pack(PACKS_DIR / "ja" / "pack.yaml")

    bad_missing = copy.deepcopy(ja)
    del bad_missing["title"]
    assert any("title" in e for e in packs.validate_pack(bad_missing))

    bad_dup = copy.deepcopy(ja)
    bad_dup["items"].append(copy.deepcopy(bad_dup["items"][0]))
    assert any("duplicate item_id" in e for e in packs.validate_pack(bad_dup))

    bad_kind = copy.deepcopy(ja)
    bad_kind["items"][0]["kind"] = "podcast"
    assert any("invalid kind" in e for e in packs.validate_pack(bad_kind))

    bad_level = copy.deepcopy(ja)
    bad_level["items"][0]["level"] = "n1"
    assert any("not in pack levels" in e for e in packs.validate_pack(bad_level))

    bad_paradigm = copy.deepcopy(ja)
    morph_item = next(i for i in bad_paradigm["items"] if i["kind"] == "morphology")
    morph_item["payload"]["paradigm"] = "ja.verb.missing"
    assert any("unknown paradigm" in e for e in packs.validate_pack(bad_paradigm))

    bad_stroke = copy.deepcopy(ja)
    script_item = next(i for i in bad_stroke["items"] if i["kind"] == "script")
    script_item["payload"]["strokes"] = ["Z"]
    assert any("strokes[0]" in e for e in packs.validate_pack(bad_stroke))

    bad_cloze = copy.deepcopy(ja)
    cloze_item = next(i for i in bad_cloze["items"] if i["kind"] == "cloze")
    cloze_item["payload"]["prompt"] = "no blank here"
    assert any("___" in e for e in packs.validate_pack(bad_cloze))

    bad_accepted = copy.deepcopy(ja)
    vocab_item = next(i for i in bad_accepted["items"] if i["kind"] == "vocab")
    vocab_item["payload"]["accepted"] = []
    assert any("accepted" in e for e in packs.validate_pack(bad_accepted))


def test_japanese_morphology_inflections_and_irregulars():
    ja = packs.load_pack(PACKS_DIR / "ja" / "pack.yaml")
    drills = {(d.lemma, d.form_id): d for d in morphology.generate_drills(ja)}

    # Ichidan: 食べる
    assert drills[("食べる", "polite")].expected_surface == "食べます"
    assert drills[("食べる", "negative")].expected_surface == "食べない"
    assert drills[("食べる", "past")].expected_surface == "食べた"
    assert drills[("食べる", "te_form")].expected_surface == "食べて"
    assert drills[("食べる", "potential")].expected_surface == "食べられる"
    assert drills[("食べる", "causative")].expected_surface == "食べさせる"

    # Godan regular + 行く irregular
    assert drills[("書く", "polite")].expected_surface == "書きます"
    assert drills[("書く", "negative")].expected_surface == "書かない"
    assert drills[("書く", "past")].expected_surface == "書いた"
    assert drills[("書く", "te_form")].expected_surface == "書いて"
    assert drills[("飲む", "past")].expected_surface == "飲んだ"
    assert drills[("飲む", "te_form")].expected_surface == "飲んで"
    assert drills[("行く", "past")].expected_surface == "行った"
    assert drills[("行く", "past")].expected_reading == "いった"
    assert drills[("行く", "te_form")].expected_surface == "行って"
    assert drills[("行く", "te_form")].expected_reading == "いって"

    # Godan -う negative must be -わない (not -あない)
    kau = morphology.inflect("買う", "かう", "ja.verb.godan", ja["morphology_rules"]["ja.verb.godan"], "negative")
    assert kau.surface == "買わない"
    assert kau.inflected_reading == "かわない"

    # I-adjective regular + いい irregular
    assert drills[("高い", "negative")].expected_surface == "高くない"
    assert drills[("高い", "past")].expected_surface == "高かった"
    assert drills[("高い", "adverbial")].expected_surface == "高く"
    assert drills[("いい", "negative")].expected_surface == "よくない"
    assert drills[("いい", "past")].expected_surface == "よかった"
    assert drills[("いい", "past_negative")].expected_surface == "よくなかった"
    assert drills[("いい", "adverbial")].expected_surface == "よく"


def test_hindi_morphology_inflections_and_irregulars():
    hi = packs.load_pack(PACKS_DIR / "hi" / "pack.yaml")
    drills = {(d.lemma, d.form_id): d for d in morphology.generate_drills(hi)}

    # Verbs (including cross-script Devanagari surface + Latin reading rules)
    assert drills[("खाना", "habitual_masc_sg")].expected_surface == "खाता है"
    assert drills[("खाना", "habitual_masc_sg")].expected_reading == "khaata hai"
    assert drills[("खाना", "habitual_fem_sg")].expected_surface == "खाती है"
    assert drills[("खाना", "habitual_masc_pl")].expected_surface == "खाते हैं"
    assert drills[("खाना", "imperative_polite")].expected_surface == "खाइए"
    assert drills[("पढ़ना", "imperative_polite")].expected_surface == "पढ़िए"
    assert drills[("करना", "imperative_polite")].expected_surface == "कीजिए"
    assert drills[("करना", "imperative_polite")].expected_reading == "kiijiye"

    # Masculine -ा nouns
    assert drills[("लड़का", "plural")].expected_surface == "लड़के"
    assert drills[("लड़का", "plural")].expected_reading == "ladke"
    assert drills[("लड़का", "oblique_pl")].expected_surface == "लड़कों"
    assert drills[("कमरा", "oblique_sg")].expected_surface == "कमरे"
    assert drills[("कमरा", "oblique_pl")].expected_surface == "कमरों"


def test_committed_offline_forms_match_the_engine():
    """The app bundles ``forms.json``; regenerate it with ``bhasa packs forms``."""
    for path in packs.discover_packs(PACKS_DIR):
        expected = morphology.offline_forms(packs.load_pack(path))
        target = path.with_name("forms.json")
        committed = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        assert committed == expected, f"{target} is stale: run `bhasa/bin/bhasa packs forms`"


def test_write_offline_forms_covers_irregulars(tmp_path: Path):
    for pack_id in ("ja", "hi"):
        target = tmp_path / pack_id
        target.mkdir()
        shutil.copy(PACKS_DIR / pack_id / "pack.yaml", target / "pack.yaml")
        shutil.copytree(PACKS_DIR / pack_id / "audio", target / "audio")
    written = packs.write_offline_forms(tmp_path, pack_id="ja")
    assert written == [tmp_path / "ja" / "forms.json"]
    forms = json.loads(written[0].read_text(encoding="utf-8"))
    past = next(f for f in forms["morph.iku"] if f["form_id"] == "past")
    assert past["accepted"] == ["行った", "いった"]


def test_grade_answer_normalization_and_distractors():
    distractors = [
        {"text": "に", "confused_with": "cloze.destination_ni", "error_tag": "particle_ni_de"},
    ]
    res_ok = morphology.grade_answer(["で", "de"], "  DE。 ", distractors=distractors)
    assert res_ok.correct is True
    assert res_ok.normalized_response == "de"

    res_conf = morphology.grade_answer(["で", "de"], "に", distractors=distractors)
    assert res_conf.correct is False
    assert res_conf.confused_with == "cloze.destination_ni"
    assert res_conf.error_tags == ["particle_ni_de"]

    res_other = morphology.grade_answer(["で", "de"], "を", default_error_tag="wrong_particle")
    assert res_other.correct is False
    assert res_other.confused_with is None
    assert res_other.error_tags == ["wrong_particle"]


def test_beta_lessons_audio_assets_and_cross_references():
    for pack_id in ("ja", "hi"):
        pack_dir = PACKS_DIR / pack_id
        pack = packs.load_pack(pack_dir / "pack.yaml")
        assert pack["version"] == "1.1.0"
        assert pack["attribution"]["license"] == "CC0-1.0"
        assert (PACKS_DIR / "ATTRIBUTION.md").is_file()

        lessons = {l["lesson_id"]: l for l in pack.get("lessons") or []}
        assert {"lesson_1", "review_1"}.issubset(lessons.keys())
        assert lessons["lesson_1"]["kind"] == "lesson"
        assert lessons["review_1"]["kind"] == "review"

        items_by_id = {i["item_id"]: i for i in pack["items"]}
        audio_items = [i for i in pack["items"] if i["kind"] == "audio"]
        assert len(audio_items) >= 3
        for item in audio_items:
            p = item["payload"]
            asset_path = pack_dir / p["audio_file"]
            assert asset_path.is_file()
            assert p["license"] in {"CC0-1.0", "Apache-2.0", "MIT", "CC-BY-4.0"}
            assert p["attribution"]
            with wave.open(str(asset_path), "rb") as wf:
                assert wf.getnchannels() == 1
                assert wf.getsampwidth() == 2
                assert wf.getframerate() == 16000
                actual_ms = round(1000 * wf.getnframes() / wf.getframerate())
                assert abs(actual_ms - p["duration_ms"]) <= 20
            assert len(p["pitch_contour"]) >= 5

        passages = [i for i in pack["items"] if i["kind"] == "passage"]
        assert len(passages) >= 2
        for passage in passages:
            for q in passage["payload"]["questions"]:
                res = morphology.grade_answer(q["accepted"], q["accepted"][0])
                assert res.correct is True

        # Every item with accepted answers accepts its canonical first answer.
        for item in pack["items"]:
            accepted = item["payload"].get("accepted")
            if accepted:
                assert morphology.grade_answer(accepted, accepted[0]).correct is True
            for cid in item["payload"].get("confusables") or []:
                assert cid in items_by_id
            for d in item["payload"].get("distractors") or []:
                if d.get("confused_with"):
                    assert d["confused_with"] in items_by_id


def test_pack_validation_rejects_broken_assets_and_dangling_refs(tmp_path: Path):
    ja = packs.load_pack(PACKS_DIR / "ja" / "pack.yaml")

    bad_audio = copy.deepcopy(ja)
    audio_item = next(i for i in bad_audio["items"] if i["kind"] == "audio")
    audio_item["payload"]["audio_file"] = "audio/missing.wav"
    assert any("missing asset" in e for e in packs.validate_pack(bad_audio, base_dir=PACKS_DIR / "ja"))

    bad_ref = copy.deepcopy(ja)
    cloze_item = next(i for i in bad_ref["items"] if i["kind"] == "cloze")
    cloze_item["payload"]["distractors"] = [{"text": "x", "confused_with": "cloze.does_not_exist"}]
    assert any("confused_with" in e for e in packs.validate_pack(bad_ref))

    bad_lesson = copy.deepcopy(ja)
    bad_lesson["lessons"][0]["item_ids"].append("vocab.missing")
    assert any("unknown item_id 'vocab.missing'" in e for e in packs.validate_pack(bad_lesson))


def test_load_pack_raises_validation_error(tmp_path: Path):
    bad = tmp_path / "pack.yaml"
    bad.write_text("pack_id: bad\n", encoding="utf-8")
    with pytest.raises(packs.PackValidationError) as excinfo:
        packs.load_pack(bad)
    assert excinfo.value.errors
