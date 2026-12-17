"""
Seed the database with a few example subscriptions and one working delivery
so the API has something to show straight after a fresh install.

Usage:  python seed_demo.py
"""
import asyncio

from app.config import settings
from app.database import db
from app.worker import process_queue

SUBSCRIPTIONS = [
    {
        "name": "Application log",
        "channel": "log",
        "events": ["*"],
        "target": "stdout",
        "webhook_format": "json",
        "subject_template": None,
        "body_template": None,
        "enabled": 1,
    },
    {
        "name": "Discord - new bookings",
        "channel": "webhook",
        "events": ["booking.*", "payment.received"],
        "target": "https://discord.com/api/webhooks/REPLACE_ME/REPLACE_ME",
        "webhook_format": "discord",
        "subject_template": "\U0001f6e5 {{event}}",
        "body_template": (
            "Booking **{{booking_ref}}**\n"
            "Client: {{client_name}}\n"
            "Total: {{total}} {{currency}}"
        ),
        # Disabled until you paste a real webhook URL.
        "enabled": 0,
    },
    {
        "name": "Customer receipt email",
        "channel": "email",
        "events": ["payment.received"],
        "target": "customer@example.com",
        "webhook_format": "json",
        "subject_template": "Your receipt for {{booking_ref}}",
        "body_template": "Hi {{client_name}},\n\nWe received {{total}} {{currency}}.\n\nThank you!",
        # Disabled until SMTP_ENABLED=true is configured in .env
        "enabled": 0,
    },
]


async def _send_sample(log_subscription_id: int) -> None:
    db.create_deliveries(
        subscription_ids=[log_subscription_id],
        event="booking.created",
        subject="[Notify Hub] Booking Created",
        body="booking_ref: MT-2026-0042\nclient_name: Claire Martin\ntotal: 2029.0 EUR",
        data={
            "booking_ref": "MT-2026-0042",
            "client_name": "Claire Martin",
            "total": 2029.0,
            "currency": "EUR",
        },
    )
    outcome = await process_queue()
    print(f"  queued + processed: {outcome}")


def main() -> None:
    db.init_db()
    existing = db.list_subscriptions()
    if existing:
        print(f"Database already contains {len(existing)} subscription(s) - skipping seed.")
        return

    log_id = None
    for sub in SUBSCRIPTIONS:
        created = db.create_subscription(sub)
        flag = "enabled " if created["enabled"] else "disabled"
        print(f"  {created['id']}. {created['name']:<28} {created['channel']:<8} "
              f"{','.join(created['events']):<24} {flag}")

    log_sub = next((s for s in db.list_subscriptions() if s["channel"] == "log"), None)
    if log_sub:
        log_id = log_sub["id"]

    print("\nSending a sample booking.created event to the log channel...")
    asyncio.run(_send_sample(log_id))

    print("\nTry:")
    print("  GET  http://localhost:8000/subscriptions")
    print("  GET  http://localhost:8000/deliveries")
    print("  POST http://localhost:8000/notify   (see README for a body)")
    if not settings.dry_run:
        print("\nTip: set DRY_RUN=true in .env to demo everything without real I/O.")


if __name__ == "__main__":
    main()
