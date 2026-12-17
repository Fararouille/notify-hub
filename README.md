# Notify Hub

[![CI](https://github.com/Fararouille/notify-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/Fararouille/notify-hub/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![License](https://img.shields.io/badge/license-MIT-green)

A self-hosted notification hub for your booking apps: **one `POST /notify` fans an event out to every destination that cares about it**, with a full delivery log and automatic retries.

Right now your booking widgets write a row to SQLite and that's it — nobody finds out. This fixes that.

- **Channels** — `webhook` (Discord / Slack / n8n / Zapier / anything that takes JSON), `email` (SMTP), `log`
- **Event matching** — glob patterns like `booking.*`, `payment.received`, or `*` for everything
- **Templates** — per-subscription `{{placeholders}}` filled from the event payload
- **Reliable delivery** — exponential backoff, configurable attempts, manual requeue
- **Full audit log** — status, attempts, error text, and the *exact* subject/body that went out
- **Zero external dependencies** — SQLite + stdlib + httpx, no Redis, no Celery, no broker

## Quick Start

```bash
git clone https://github.com/Fararouille/notify-hub.git
cd notify-hub
run.bat          # Windows - venv, install, seed demo data, start server
```

Or manually:

```bash
python -m venv venv
venv\Scripts\activate        # Windows
# source venv/bin/activate   # Linux / macOS
pip install -r requirements.txt
python seed_demo.py          # 3 example subscriptions + one working delivery
python main.py
```

Docs at **http://localhost:8000/docs**.

## 5-minute integration

### 1. Register a destination

```bash
# Discord (webhook_format=discord gives you a nice bold message)
curl -X POST http://localhost:8000/subscriptions \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Discord - new bookings",
    "channel": "webhook",
    "target": "https://discord.com/api/webhooks/123/abc",
    "webhook_format": "discord",
    "events": ["booking.*", "payment.received"],
    "subject_template": "{{event}}",
    "body_template": "Booking **{{booking_ref}}**\nClient: {{client_name}}\nTotal: {{total}} {{currency}}"
  }'
```

`channel` is one of `webhook`, `email`, `log`. `events` are globs - `booking.*` matches `booking.created` and `booking.cancelled`.

### 2. Fire an event

```bash
curl -X POST http://localhost:8000/notify \
  -H "Content-Type: application/json" \
  -d '{
    "event": "booking.created",
    "data": {
      "booking_ref": "MT-2026-0042",
      "client_name": "Claire Martin",
      "total": 2029,
      "currency": "EUR"
    }
  }'
```

```json
{ "accepted": 1, "matched_subscriptions": [1], "delivery_ids": [2] }
```

### 3. Check what happened

```bash
curl http://localhost:8000/deliveries
```

```json
{
  "id": 2,
  "event": "booking.created",
  "status": "sent",
  "attempts": 1,
  "detail": "webhook responded 200",
  "sent_subject": "Booking **MT-2026-0042**",
  "sent_body": "Booking **MT-2026-0042**\nClient: Claire Martin\nTotal: 2029 EUR",
  "sent_at": "2026-12-17 18:13:24"
}
```

`sent_subject` / `sent_body` record the **exact** rendered message, so you can always answer "what did the customer actually receive?"

## API Endpoints

### System
| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/health` | Liveness probe with queue stats (stays open when API key auth is on) |
| GET | `/` | Service info |

### Subscriptions
| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/subscriptions` | List, filter by `channel` or `enabled` |
| POST | `/subscriptions` | Register a destination |
| GET | `/subscriptions/{id}` | One subscription (includes `placeholders` used by its templates) |
| PATCH | `/subscriptions/{id}` | Update name, target, events, templates or `enabled` |
| DELETE | `/subscriptions/{id}` | Remove it (delivery history is kept) |
| POST | `/subscriptions/{id}/test` | Send a `system.test` message **now** and report the result |

### Sending & log
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/notify` | Queue an event (`?process=true` drains immediately) |
| POST | `/deliveries/process` | Drain the queue now (cron / tests / retry button) |
| GET | `/deliveries` | Filter by `status`, `event`, `subscription_id`; paginate |
| GET | `/deliveries/{id}` | One delivery |
| POST | `/deliveries/{id}/retry` | Requeue a failed or cancelled delivery (`?process=true` to send now) |

Delivery statuses: `pending` → `sent` / `failed` / `cancelled`.

## Using it from your booking widgets

In `mototour-widget`, `tour-booking-widget` or `nile-aviation-widget`, after a booking row is inserted:

```python
import httpx

async def notify_booking(booking: dict) -> None:
    await httpx.AsyncClient().post(
        f"{NOTIFY_URL}/notify",
        json={
            "event": "booking.created",
            "data": {
                "booking_ref": booking["reference"],
                "client_name": booking["client_name"],
                "program": booking["program_slug"],
                "total": booking["total_price"],
                "currency": "EUR",
            },
        },
    )
```

The background worker picks it up within `WORKER_INTERVAL` seconds and fans it out. If Discord is down it retries with backoff instead of losing the message.

## Configuration (`.env`)

Copy `.env.example` to `.env`:

```
SQLITE_PATH=./notify.db
API_PORT=8000
API_KEY=                      # empty = open (dev)

WORKER_ENABLED=true           # background queue drainer
WORKER_INTERVAL=2             # seconds between drains
MAX_ATTEMPTS=3                # give up after this many
RETRY_BACKOFF_SECONDS=5       # 5s, 10s, 20s ... exponential
WEBHOOK_TIMEOUT=10

DRY_RUN=false                 # true = nothing leaves the machine (great for demos)

SMTP_ENABLED=false            # turn on the email channel
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=you@gmail.com
SMTP_PASSWORD=your-app-password
SMTP_FROM=you@gmail.com
SMTP_STARTTLS=true
```

> **Gmail users:** create an [App Password](https://myaccount.google.com/apppasswords) and use that, not your real password.

### Two safety valves

- **`DRY_RUN=true`** — every channel reports success without any real I/O. Use it to demo or debug templates safely.
- **`API_KEY=...`** — requires `X-API-Key: ...` on every request. `/health` stays open for uptime monitors.

## Testing

```bash
pytest
```

```
31 passed
```

The suite includes a **real local HTTP server** that records webhook payloads, so JSON and Discord formatting are verified against actual bytes on the wire - not mocks. The background worker is disabled during tests for determinism; tests drain the queue on demand.

CI runs on every push: **Ubuntu + Windows × Python 3.11 + 3.12**, then boots the live server, sends an event, drains the queue and fails unless something was really delivered.

## Project Structure

```
notify-hub/
├── main.py                  # FastAPI app + background worker loop
├── seed_demo.py             # example subscriptions + sample delivery
├── run.bat                  # One-click start (Windows)
├── requirements.txt
├── pytest.ini
├── .env.example
├── app/
│   ├── config.py            # Settings (pydantic-settings)
│   ├── database.py          # SQLite layer: subscriptions + deliveries
│   ├── models.py            # Pydantic request/response models
│   ├── templates.py         # {{ placeholder }} renderer
│   ├── channels.py          # log / webhook / email senders
│   ├── worker.py            # queue drain, retry & backoff
│   ├── auth.py              # Optional API key dependency
│   └── routes/
│       ├── subscriptions.py # CRUD + test send
│       └── notify.py        # POST /notify + delivery log
├── tests/
│   └── test_api.py          # 31 tests
└── .github/workflows/ci.yml # GitHub Actions
```

## License

MIT © Youssef Elgharib
