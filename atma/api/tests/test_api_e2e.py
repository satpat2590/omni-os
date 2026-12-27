"""Atma's API end to end on a real database: create a task, complete it, see the points land."""


def test_a_task_goes_from_created_to_completed_with_points(owner_app, clean_db):
    http = owner_app
    r = http.post("/api/tasks", json={"title": "Learn the hiragana alphabet"})
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["title"] == "Learn the hiragana alphabet"
    assert clean_db.table("tasks").select("assigned_to").eq("id", task["id"]).execute().data == [{"assigned_to": 1}]

    listed = http.get("/api/tasks")
    assert listed.status_code == 200 and [t["id"] for t in listed.json()] == [task["id"]]

    done = http.post(f"/api/tasks/{task['id']}/complete", json={})
    assert done.status_code == 200, done.text
    rows = clean_db.table("task_completions").select("task_id, points").execute().data
    assert len(rows) == 1 and rows[0]["task_id"] == task["id"] and rows[0]["points"] > 0

    completed = http.get("/api/completions")
    assert completed.status_code == 200, completed.text
    assert completed.json()[0]["task_title"] == "Learn the hiragana alphabet"

    assert http.get("/api/summary/domains").status_code == 200
    assert http.get("/api/skill-tree").status_code == 200


def test_writes_need_a_token(owner_app):
    assert owner_app.post("/api/tasks", json={"title": "x"}, headers={"Authorization": ""}).status_code == 401
