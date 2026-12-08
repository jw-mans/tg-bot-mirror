"""HTTP relay: stubbed Telegram, no network."""

import base64
import time

import pytest
from fastapi.testclient import TestClient

from tests.fakes import PNG, FakeBot

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture
def client(monkeypatch):
    fake = FakeBot()
    import app.main as main

    monkeypatch.setattr(main, "Bot", lambda *a, **kw: fake)
    with TestClient(main.app) as c:
        c.fake = fake
        yield c


def wait_done(client, job_id):
    for _ in range(100):
        body = client.get(f"/send/{job_id}", headers=AUTH).json()
        if body["status"] in ("done", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_auth_required(client):
    assert client.post("/send", json={"chats": [1], "text": "hi"}).status_code == 401
    bad = client.post(
        "/send", json={"chats": [1], "text": "hi"}, headers={"Authorization": "Bearer nope"}
    )
    assert bad.status_code == 403


def test_text_to_named_target_and_explicit_chats(client):
    r = client.post(
        "/send",
        json={"target": "alerts", "chats": [-1003333333333], "text": "hello"},
        headers=AUTH,
    )
    assert r.status_code == 202, r.text
    assert r.json()["chats"] == 3

    job = wait_done(client, r.json()["job_id"])
    assert (job["status"], job["sent"], job["failed"]) == ("done", 3, 0)
    assert [c[0] for c in client.fake.calls] == ["send_message"] * 3


def test_image_uploaded_once_then_reused_by_file_id(client):
    r = client.post(
        "/send",
        json={"target": "alerts", "text": "caption", "image_base64": base64.b64encode(PNG).decode()},
        headers=AUTH,
    )
    job = wait_done(client, r.json()["job_id"])
    assert (job["sent"], job["failed"]) == (2, 0)

    photos = [kw for name, kw in client.fake.calls if name == "send_photo"]
    assert len(photos) == 2
    assert not isinstance(photos[0]["photo"], str)  # first is a real upload
    assert photos[1]["photo"] == "FILEID-REUSED"  # rest reuse the file_id
    assert photos[0]["caption"] == "caption"


def test_long_text_with_image_splits_into_photo_plus_messages(client):
    long_text = "x" * 5000  # over the 1024 caption limit and the 4096 text limit
    r = client.post(
        "/send", json={"chats": [-1004444444444], "text": long_text, "image_url": "https://e/x.jpg"}, headers=AUTH
    )
    job = wait_done(client, r.json()["job_id"])
    assert job["sent"] == 1
    names = [n for n, _ in client.fake.calls]
    assert names == ["send_photo", "send_message", "send_message"]
    photo_kwargs = client.fake.calls[0][1]
    assert photo_kwargs["caption"] is None
    assert len(job["results"][0]["message_ids"]) == 3


def test_forum_topic_thread_id_passed_through(client):
    r = client.post("/send", json={"target": "topic", "text": "hi"}, headers=AUTH)
    wait_done(client, r.json()["job_id"])
    assert client.fake.calls[0][1]["message_thread_id"] == 7


def test_multipart_upload(client):
    r = client.post(
        "/send/upload",
        data={"target": "alerts", "text": "from file"},
        files={"file": ("pic.png", PNG, "image/png")},
        headers=AUTH,
    )
    assert r.status_code == 202, r.text
    job = wait_done(client, r.json()["job_id"])
    assert (job["sent"], job["failed"]) == (2, 0)
    assert client.fake.calls[0][1]["caption"] == "from file"


def test_multipart_with_json_payload_field(client):
    r = client.post(
        "/send/upload",
        data={"payload": '{"chats": [-1005555555555], "text": "json field", "as_document": true}'},
        files={"file": ("pic.png", PNG, "image/png")},
        headers=AUTH,
    )
    assert r.status_code == 202, r.text
    wait_done(client, r.json()["job_id"])
    assert client.fake.calls[0][0] == "send_document"


def test_unknown_target_is_404(client):
    r = client.post("/send", json={"target": "nope", "text": "hi"}, headers=AUTH)
    assert r.status_code == 404


def test_rejects_empty_and_conflicting_payloads(client):
    assert client.post("/send", json={"chats": [1]}, headers=AUTH).status_code == 422
    assert client.post("/send", json={"text": "hi"}, headers=AUTH).status_code == 422
    both = client.post(
        "/send",
        json={"chats": [1], "image_url": "https://e/x.jpg", "image_base64": "aGk="},
        headers=AUTH,
    )
    assert both.status_code == 422


def test_oversized_base64_rejected(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "max_image_bytes", 10)
    r = client.post(
        "/send",
        json={"chats": [1], "image_base64": base64.b64encode(b"x" * 100).decode()},
        headers=AUTH,
    )
    assert r.status_code == 413
