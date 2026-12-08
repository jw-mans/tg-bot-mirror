"""HTTP face of the knowledge base: the same notes the chat side writes."""

import pytest
from fastapi.testclient import TestClient

from tests.fakes import FakeBot

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture
def client(monkeypatch):
    import app.main as main

    monkeypatch.setattr(main, "Bot", lambda *a, **kw: FakeBot())
    with TestClient(main.app) as c:
        yield c


def test_auth_required(client):
    assert client.get("/kb/list").status_code == 401


def test_put_get_append_and_history(client):
    r = client.put(
        "/kb/note/notes/deploy/checklist",
        json={"text": "restart the worker", "author_name": "n8n"},
        headers=AUTH,
    )
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 1

    r = client.put(
        "/kb/note/notes/deploy/checklist",
        json={"text": "then check the logs", "mode": "append"},
        headers=AUTH,
    )
    assert r.json()["revision"] == 2

    note = client.get("/kb/note/notes/deploy/checklist", headers=AUTH).json()
    assert note["text"] == "restart the worker\n\nthen check the logs"

    history = client.get("/kb/history/notes/deploy/checklist", headers=AUTH).json()
    assert [row["revision"] for row in history["revisions"]] == [1]

    reverted = client.post(
        "/kb/revert/notes/deploy/checklist", params={"revision": 1}, headers=AUTH
    ).json()
    assert reverted["text"] == "restart the worker"


def test_list_and_search(client):
    client.put("/kb/note/notes/a", json={"text": "alpha text"}, headers=AUTH)
    client.put("/kb/note/notes/deep/b", json={"text": "beta text"}, headers=AUTH)

    root = client.get("/kb/list", headers=AUTH).json()
    assert root["folders"] == ["notes"]

    inside = client.get("/kb/list", params={"prefix": "notes"}, headers=AUTH).json()
    assert inside["folders"] == ["deep"]
    assert [n["path"] for n in inside["notes"]] == ["notes/a"]

    found = client.get("/kb/search", params={"q": "beta"}, headers=AUTH).json()
    assert [n["path"] for n in found] == ["notes/deep/b"]


def test_missing_note_and_bad_path(client):
    assert client.get("/kb/note/notes/nope", headers=AUTH).status_code == 404
    assert client.get("/kb/note/..%2F..%2Fetc", headers=AUTH).status_code in (404, 422)
    assert client.put("/kb/note/notes/x", json={"text": "  "}, headers=AUTH).status_code == 422


def test_delete(client):
    client.put("/kb/note/notes/x", json={"text": "bye"}, headers=AUTH)
    r = client.delete("/kb/note/notes/x", headers=AUTH)
    assert r.status_code == 200 and r.json()["deleted"] == "notes/x"
    assert client.get("/kb/note/notes/x", headers=AUTH).status_code == 404


def test_attachment_download_404_without_file(client):
    client.put("/kb/note/notes/x", json={"text": "no file here"}, headers=AUTH)
    assert client.get("/kb/file/notes/x", headers=AUTH).status_code == 404


def test_stats(client):
    client.put("/kb/note/notes/x", json={"text": "one"}, headers=AUTH)
    stats = client.get("/kb/stats", headers=AUTH).json()
    assert stats["notes"] == 1
