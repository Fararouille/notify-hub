"""
Test suite for Notify Hub.

Each test gets its own throwaway SQLite file, and the background worker is
disabled so queue behaviour is fully deterministic (tests drain it on demand
via POST /deliveries/process).
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

import app.config as config
from app.database import db
from app.templates import find_fields, render
from main import app


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = str(tmp_path / "notify.db")
    monkeypatch.setattr(config.settings, "sqlite_path", db_path)
    monkeypatch.setattr(config.settings, "api_key", "")
    monkeypatch.setattr(config.settings, "worker_enabled", False)
    monkeypatch.setattr(config.settings, "dry_run", False)
    monkeypatch.setattr(config.settings, "smtp_enabled", False)
    monkeypatch.setattr(config.settings, "max_attempts", 3)
    # zero backoff so retries can be exercised without sleeping
    monkeypatch.setattr(config.settings, "retry_backoff_seconds", 0)
    monkeypatch.setattr(db, "path", db_path)
    db._local = threading.local()
    db.init_db()

    with TestClient(app) as test_client:
        yield test_client

    db.close()
    db._local = threading.local()


@pytest.fixture()
def webhook_server():
    """A real local HTTP server that records every webhook it receives."""
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - stdlib naming
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length)
            received.append(
                {
                    "path": self.path,
                    "body": json.loads(raw or b"{}"),
                    "content_type": self.headers.get("Content-Type"),
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *args):  # keep test output clean
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    class Handle:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        requests = received

    yield Handle
    server.shutdown()
    server.server_close()


def dead_url() -> str:
    """A URL that is guaranteed to refuse connections."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}/"


def make_subscription(client, **overrides):
    payload = {
        "name": "Test sub",
        "channel": "log",
        "target": "stdout",
        **overrides,
    }
    response = client.post("/subscriptions", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def drain(client):
    response = client.post("/deliveries/process")
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# System
# ---------------------------------------------------------------------------

def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["service"] == "Notify Hub"
    assert body["worker_enabled"] is False
    assert body["dry_run"] is False
    assert body["stats"]["subscriptions"] == 0


def test_root_lists_entry_points(client):
    body = client.get("/").json()
    assert body["docs"] == "/docs"
    assert body["notify"] == "POST /notify"


# ---------------------------------------------------------------------------
# Subscriptions
# ---------------------------------------------------------------------------

def test_create_and_list_subscriptions(client):
    created = make_subscription(client, name="App log", events=["booking.*"])
    assert created["id"] == 1
    assert created["channel"] == "log"
    assert created["events"] == ["booking.*"]
    assert created["enabled"] is True

    listing = client.get("/subscriptions").json()
    assert len(listing) == 1
    assert listing[0]["name"] == "App log"


def test_webhook_target_must_be_a_url(client):
    response = client.post(
        "/subscriptions",
        json={"name": "bad", "channel": "webhook", "target": "not-a-url"},
    )
    assert response.status_code == 422


def test_email_target_must_be_an_address(client):
    response = client.post(
        "/subscriptions",
        json={"name": "bad", "channel": "email", "target": "nope"},
    )
    assert response.status_code == 422


def test_event_patterns_are_validated(client):
    response = make_subscription(client, events=["booking.*", "PAYMENT.Received"])
    assert response["events"] == ["booking.*", "payment.received"]

    bad = client.post(
        "/subscriptions",
        json={"name": "bad", "channel": "log", "target": "x", "events": ["not a pattern!"]},
    )
    assert bad.status_code == 422

    empty = client.post(
        "/subscriptions",
        json={"name": "bad", "channel": "log", "target": "x", "events": []},
    )
    assert empty.status_code == 422


def test_update_and_delete_subscription(client):
    created = make_subscription(client, name="Before")

    updated = client.patch(f"/subscriptions/{created['id']}", json={"name": "After", "enabled": False})
    assert updated.status_code == 200
    assert updated.json()["name"] == "After"
    assert updated.json()["enabled"] is False

    assert client.patch(f"/subscriptions/{created['id']}", json={}).status_code == 400
    assert client.patch("/subscriptions/999", json={"name": "x"}).status_code == 404

    assert client.delete(f"/subscriptions/{created['id']}").status_code == 204
    assert client.get(f"/subscriptions/{created['id']}").status_code == 404
    assert client.delete(f"/subscriptions/{created['id']}").status_code == 404


def test_placeholders_are_reported(client):
    created = make_subscription(
        client,
        subject_template="Booking {{booking_ref}}",
        body_template="Hi {{client_name}}, total {{total}}",
    )
    assert created["placeholders"] == ["booking_ref", "client_name", "total"]


# ---------------------------------------------------------------------------
# Queueing
# ---------------------------------------------------------------------------

def test_notify_queues_for_matching_subscriptions(client):
    log_sub = make_subscription(client, name="Log", events=["*"])
    booking_sub = make_subscription(client, name="Bookings", events=["booking.*"])
    make_subscription(client, name="Payments", events=["payment.*"])

    response = client.post(
        "/notify",
        json={"event": "booking.created", "data": {"booking_ref": "MT-1"}},
    )
    assert response.status_code == 202, response.text
    body = response.json()

    # '*' and 'booking.*' match, 'payment.*' does not
    assert sorted(body["matched_subscriptions"]) == sorted([log_sub["id"], booking_sub["id"]])
    assert body["accepted"] == 2
    assert len(body["delivery_ids"]) == 2

    # worker is off, so everything stays pending until we drain it
    deliveries = client.get("/deliveries").json()
    assert deliveries["total"] == 2
    assert all(d["status"] == "pending" for d in deliveries["items"])


def test_notify_with_no_matches_is_accepted(client):
    response = client.post("/notify", json={"event": "nothing.matches.this"})
    assert response.status_code == 202
    assert response.json()["accepted"] == 0


def test_notify_can_target_specific_subscriptions(client):
    a = make_subscription(client, name="A", events=["*"])
    b = make_subscription(client, name="B", events=["*"])

    body = client.post(
        "/notify",
        json={"event": "system.test", "subscription_ids": [a["id"]]},
    ).json()
    assert body["matched_subscriptions"] == [a["id"]]
    assert b["id"] not in body["matched_subscriptions"]


def test_notify_defaults_and_overrides(client):
    make_subscription(client, events=["*"])
    client.post(
        "/notify",
        json={"event": "booking.created", "data": {"booking_ref": "MT-9", "total": 10}},
    )
    auto = client.get("/deliveries").json()["items"][0]
    assert auto["subject"] == "[Notify Hub] Booking Created"
    assert "booking_ref: MT-9" in auto["body"]
    assert "total: 10" in auto["body"]

    client.post(
        "/notify",
        json={"event": "payment.received", "subject": "Custom", "body": "Custom body"},
    )
    custom = [d for d in client.get("/deliveries").json()["items"] if d["event"] == "payment.received"][0]
    assert custom["subject"] == "Custom"
    assert custom["body"] == "Custom body"


def test_invalid_event_name_rejected(client):
    response = client.post("/notify", json={"event": "Not A Valid Event"})
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Delivery - log channel
# ---------------------------------------------------------------------------

def test_log_channel_delivers(client):
    make_subscription(client, events=["*"])
    client.post("/notify", json={"event": "booking.created", "data": {"ref": "X"}})

    outcome = drain(client)
    assert outcome == {"processed": 1, "sent": 1, "failed": 0, "requeued": 0, "cancelled": 0}

    delivery = client.get("/deliveries").json()["items"][0]
    assert delivery["status"] == "sent"
    assert delivery["attempts"] == 1
    assert delivery["sent_at"] is not None


def test_subscription_templates_are_applied(client):
    make_subscription(
        client,
        events=["*"],
        subject_template="Booking {{booking_ref}}",
        body_template="Client {{client_name}} owes {{total}} {{currency}}",
    )
    client.post(
        "/notify",
        json={
            "event": "booking.created",
            "data": {"booking_ref": "MT-77", "client_name": "Claire", "total": 2029, "currency": "EUR"},
        },
    )
    drain(client)

    delivery = client.get("/deliveries").json()["items"][0]
    assert delivery["subject"] == "[Notify Hub] Booking Created"  # queued default
    assert delivery["sent_subject"] == "Booking MT-77"  # what actually went out
    assert delivery["sent_body"] == "Client Claire owes 2029 EUR"


# ---------------------------------------------------------------------------
# Delivery - webhook channel
# ---------------------------------------------------------------------------

def test_webhook_channel_posts_json(client, webhook_server):
    make_subscription(
        client,
        channel="webhook",
        target=f"{webhook_server.url}/hook",
        events=["*"],
        webhook_format="json",
    )
    client.post("/notify", json={"event": "booking.created", "data": {"ref": "MT-1"}})

    outcome = drain(client)
    assert outcome["sent"] == 1

    delivery = client.get("/deliveries").json()["items"][0]
    assert delivery["status"] == "sent"
    assert "webhook responded 200" in delivery["detail"]


def test_webhook_payload_shape(client, webhook_server):
    make_subscription(
        client,
        name="JSON hook",
        channel="webhook",
        target=f"{webhook_server.url}/hook",
        events=["*"],
        webhook_format="json",
    )
    client.post(
        "/notify",
        json={"event": "booking.created", "data": {"ref": "MT-1", "total": 10}},
    )
    drain(client)

    assert len(webhook_server.requests) == 1
    request = webhook_server.requests[0]
    assert request["path"] == "/hook"
    assert request["content_type"] == "application/json"

    payload = request["body"]
    assert payload["event"] == "booking.created"
    assert payload["data"] == {"ref": "MT-1", "total": 10}
    assert payload["subject"] == "[Notify Hub] Booking Created"
    assert "ref: MT-1" in payload["body"]
    assert payload["subscription"]["name"] == "JSON hook"
    assert isinstance(payload["delivery_id"], int)


def test_webhook_discord_format(client, webhook_server):
    make_subscription(
        client,
        name="Discord",
        channel="webhook",
        target=f"{webhook_server.url}/discord",
        events=["*"],
        webhook_format="discord",
    )
    client.post(
        "/notify",
        json={"event": "booking.created", "data": {"booking_ref": "MT-2"}},
        params={"process": "true"},
    )

    assert len(webhook_server.requests) == 1
    payload = webhook_server.requests[0]["body"]
    assert "content" in payload
    assert "data" not in payload  # Discord wants a flat content field
    assert payload["username"] == "Discord"
    assert payload["content"].startswith("**")
    assert "MT-2" in payload["content"]


def test_webhook_retries_then_fails(client, monkeypatch):
    make_subscription(client, channel="webhook", target=dead_url(), events=["*"])
    client.post("/notify", json={"event": "booking.created"})

    drain(client)
    first = client.get("/deliveries").json()["items"][0]
    assert first["status"] == "pending"
    assert first["attempts"] == 1
    assert first["detail"]

    drain(client)
    assert client.get("/deliveries").json()["items"][0]["attempts"] == 2

    drain(client)
    final = client.get("/deliveries").json()["items"][0]
    assert final["status"] == "failed"
    assert final["attempts"] == 3
    assert final["next_attempt_at"] is None


def test_backoff_schedules_the_next_attempt(client, monkeypatch):
    monkeypatch.setattr(config.settings, "retry_backoff_seconds", 60)
    make_subscription(client, channel="webhook", target=dead_url(), events=["*"])
    client.post("/notify", json={"event": "booking.created"})

    drain(client)
    delivery = client.get("/deliveries").json()["items"][0]
    assert delivery["status"] == "pending"
    assert delivery["next_attempt_at"] is not None

    # not due yet, so a second drain picks up nothing
    outcome = drain(client)
    assert outcome["processed"] == 0


def test_failed_delivery_can_be_retried(client):
    make_subscription(client, channel="webhook", target=dead_url(), events=["*"])
    client.post("/notify", json={"event": "booking.created"})
    drain(client)
    drain(client)
    drain(client)

    failed = client.get("/deliveries", params={"status": "failed"}).json()["items"][0]
    assert failed["status"] == "failed"

    requeued = client.post(f"/deliveries/{failed['id']}/retry").json()
    assert requeued["status"] == "pending"
    assert requeued["attempts"] == 0
    assert requeued["detail"] is None

    outcome = drain(client)
    assert outcome["processed"] == 1

    assert client.post("/deliveries/999/retry").status_code == 404


def test_unknown_delivery_returns_404(client):
    assert client.get("/deliveries/999").status_code == 404


# ---------------------------------------------------------------------------
# Delivery - email channel & disabled subscriptions
# ---------------------------------------------------------------------------

def test_email_fails_cleanly_when_smtp_is_not_configured(client):
    make_subscription(client, channel="email", target="someone@example.com", events=["*"])
    client.post("/notify", json={"event": "payment.received"})

    drain(client)
    delivery = client.get("/deliveries").json()["items"][0]
    assert delivery["status"] == "pending"  # will be retried
    assert "SMTP_ENABLED" in delivery["detail"] or "SMTP_HOST" in delivery["detail"]


def test_dry_run_marks_everything_sent(client, monkeypatch):
    monkeypatch.setattr(config.settings, "dry_run", True)
    make_subscription(client, channel="email", target="someone@example.com", events=["*"])
    make_subscription(client, channel="webhook", target=dead_url(), events=["*"])

    client.post("/notify", json={"event": "payment.received"})
    outcome = drain(client)

    assert outcome["sent"] == 2
    assert outcome["failed"] == 0
    for item in client.get("/deliveries").json()["items"]:
        assert item["status"] == "sent"
        assert "dry run" in item["detail"]


def test_disabled_subscription_cancels_the_delivery(client):
    sub = make_subscription(client, events=["*"], enabled=False)
    client.post("/notify", json={"event": "booking.created"})

    # disabled subs are not even matched, so nothing is queued
    assert client.get("/deliveries").json()["total"] == 0

    # but disabling after queueing cancels the pending work
    client.patch(f"/subscriptions/{sub['id']}", json={"enabled": True})
    client.post("/notify", json={"event": "booking.created"})
    client.patch(f"/subscriptions/{sub['id']}", json={"enabled": False})
    drain(client)

    delivery = client.get("/deliveries").json()["items"][0]
    assert delivery["status"] == "cancelled"
    assert "disabled" in delivery["detail"]


def test_deleting_a_subscription_keeps_the_delivery_history(client):
    sub = make_subscription(client, events=["*"])
    client.post("/notify", json={"event": "booking.created"})
    client.delete(f"/subscriptions/{sub['id']}")
    drain(client)

    listing = client.get("/deliveries").json()
    assert listing["total"] == 1  # the audit trail survives the subscription
    delivery = listing["items"][0]
    assert delivery["status"] == "cancelled"
    assert delivery["subscription_id"] is None
    assert delivery["subscription_name"] is None
    assert "no longer exists" in delivery["detail"]


# ---------------------------------------------------------------------------
# Test-send endpoint
# ---------------------------------------------------------------------------

def test_subscription_test_endpoint(client):
    sub = make_subscription(client, events=["*"])
    response = client.post(f"/subscriptions/{sub['id']}/test")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["delivery"]["status"] == "sent"
    assert body["delivery"]["event"] == "system.test"
    assert body["queue"]["sent"] == 1

    assert client.post("/subscriptions/999/test").status_code == 404


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------

def test_delivery_filters(client):
    a = make_subscription(client, name="A", events=["*"])
    make_subscription(client, name="B", events=["*"])

    client.post("/notify", json={"event": "booking.created"})
    client.post("/notify", json={"event": "payment.received", "subscription_ids": [a["id"]]})
    drain(client)

    assert client.get("/deliveries", params={"event": "payment.received"}).json()["total"] == 1
    # booking.created went to A and B, payment.received only to A
    assert client.get("/deliveries", params={"status": "sent"}).json()["total"] == 3
    assert client.get("/deliveries", params={"status": "failed"}).json()["total"] == 0
    assert client.get("/deliveries", params={"subscription_id": a["id"]}).json()["total"] == 2

    page = client.get("/deliveries", params={"limit": 1}).json()
    assert page["total"] == 3  # total counts every match, not just this page
    assert len(page["items"]) == 1


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

def test_api_key_required_when_configured(client, monkeypatch):
    monkeypatch.setattr(config.settings, "api_key", "super-secret")

    assert client.get("/subscriptions").status_code == 401
    assert client.post("/notify", json={"event": "x.y"}).status_code == 401
    assert client.get("/deliveries", headers={"X-API-Key": "wrong"}).status_code == 401
    assert (
        client.get("/deliveries", headers={"X-API-Key": "super-secret"}).status_code == 200
    )

    # health stays open for uptime monitors
    assert client.get("/health").status_code == 200


# ---------------------------------------------------------------------------
# Template engine
# ---------------------------------------------------------------------------

def test_template_rendering():
    assert render("Hi {{name}}", {"name": "Ana"}) == "Hi Ana"
    assert render("{{ a.b.c }}", {"a": {"b": {"c": "deep"}}}) == "deep"
    assert render("{{missing}}!", {"other": 1}) == "!"
    assert render("Total: {{total}}", {"total": 1234.5}) == "Total: 1234.5"
    assert render("Flag: {{paid}}", {"paid": True}) == "Flag: yes"
    assert render(None, {}) == ""
    assert render("", {"x": 1}) == ""


def test_find_fields():
    assert find_fields("{{a}} and {{b.c}}") == ["a", "b.c"]
    assert find_fields(None) == []
