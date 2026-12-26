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
