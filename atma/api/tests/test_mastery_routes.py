"""Mastery REST routes on the Atma bridge."""


def test_mastery_overview_and_evidence(owner_app):
    listed = owner_app.get("/api/mastery")
    assert listed.status_code == 200
    body = listed.json()
    assert body["subtree"] == "mental/languages/japanese"
    assert any(n["progress_mode"] == "dual" for n in body["nodes"])

    node = owner_app.get("/api/mastery/node", params={"node_id": "mental/languages/japanese/hiragana"})
    assert node.status_code == 200
    assert node.json()["progress_mode"] == "dual"

    evidence = owner_app.post("/api/mastery/evidence", json={
        "provider": "spotify",
        "payload": {"external_id": "imm-1", "tag": "lang:ja", "listened_ms": 5000, "name": "Japanese news"},
        "request_id": "ev-1",
    })
    assert evidence.status_code == 201, evidence.text
    assert evidence.json()["mastery"] is False

    place = owner_app.get("/api/mastery/placement")
    assert place.status_code == 200 and place.json()["opted_out"] is False


def test_refused_agent_quiz_is_forbidden(owner_app):
    refused = owner_app.post("/api/mastery/agent-quizzes", json={
        "node_id": "mental/languages/japanese/hiragana",
        "questions": [{"prompt": "a", "accepted": ["a"]}],
        "authorized": True,
    })
    assert refused.status_code == 403, refused.text
    assert "fixed exam pack" in refused.json()["error"]


def test_placement_exam_matches_whole_path_segments(owner_app):
    exact = owner_app.get("/api/mastery/placement", params={"subtree": "mental/languages/japanese/kanji"})
    assert exact.json()["exam"] == "japanese"
    lookalike = owner_app.get("/api/mastery/placement", params={"subtree": "mental/languages/japanesex"})
    assert lookalike.json()["exam"] is None
