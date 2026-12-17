"""
Delivery worker: drains the pending queue with retry/backoff.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from app import channels
from app.config import settings
from app.database import STATUS_CANCELLED, STATUS_FAILED, STATUS_PENDING, STATUS_SENT, db
from app.templates import render

logger = logging.getLogger(__name__)


def _context(delivery: Dict[str, Any], subscription: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build the template context.

    Fields from the event payload are flattened to the top level so authors
    can write ``{{client_name}}`` instead of ``{{data.client_name}}``.
    """
    data = delivery.get("data") or {}
    context: Dict[str, Any] = {
        "event": delivery.get("event"),
        "subject": delivery.get("subject"),
        "body": delivery.get("body"),
        "delivery_id": delivery.get("id"),
        "attempts": delivery.get("attempts"),
        "subscription": {
            "id": subscription.get("id"),
            "name": subscription.get("name"),
            "channel": subscription.get("channel"),
            "target": subscription.get("target"),
        },
        "data": data,
    }
    if isinstance(data, dict):
        context.update(data)
    return context


def render_message(
    delivery: Dict[str, Any], subscription: Dict[str, Any]
) -> tuple[str, str]:
    """Apply the subscription templates, falling back to the queued message."""
    context = _context(delivery, subscription)

    subject_tpl = subscription.get("subject_template")
    body_tpl = subscription.get("body_template")

    if subject_tpl:
        subject = render(subject_tpl, context).strip()
    else:
        subject = (delivery.get("subject") or "").strip()
    if not subject:
        subject = f"[Notify Hub] {delivery.get('event', 'notification')}"

    if body_tpl:
        body = render(body_tpl, context).strip()
    else:
        body = (delivery.get("body") or "").strip()
    if not body:
        body = f"Event: {delivery.get('event', '')}"

    return subject, body


def _retry_at(attempts: int) -> str:
    """Exponential backoff: 5s, 10s, 20s ... (RETRY_BACKOFF_SECONDS * 2^n)."""
    delay = settings.retry_backoff_seconds * (2 ** max(attempts - 1, 0))
    moment = datetime.now(timezone.utc) + timedelta(seconds=delay)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


async def deliver_one(delivery: Dict[str, Any]) -> str:
    """Attempt a single delivery. Returns the resulting status."""
    subscription = db.get_subscription(delivery["subscription_id"])

    if subscription is None:
        db.mark_cancelled(delivery["id"], "subscription no longer exists")
        return STATUS_CANCELLED

    if not subscription["enabled"]:
        db.mark_cancelled(delivery["id"], "subscription is disabled")
        return STATUS_CANCELLED

    subject, body = render_message(delivery, subscription)
    data = delivery.get("data") or {}

    result = await channels.send(
        subscription=subscription,
        event=delivery["event"],
        subject=subject,
        body=body,
        data=data,
        delivery_id=delivery["id"],
    )

    attempts = int(delivery.get("attempts") or 0) + 1

    if result.ok:
        db.mark_sent(delivery["id"], result.detail, subject, body)
        return STATUS_SENT

    if attempts >= settings.max_attempts:
        db.mark_failed(delivery["id"], result.detail, attempts, None)
        logger.warning(
            "delivery %s permanently failed after %s attempts: %s",
            delivery["id"], attempts, result.detail,
        )
        return STATUS_FAILED

    retry_at = _retry_at(attempts)
    db.mark_failed(delivery["id"], result.detail, attempts, retry_at)
    logger.info(
        "delivery %s failed (attempt %s/%s), retrying at %s: %s",
        delivery["id"], attempts, settings.max_attempts, retry_at, result.detail,
    )
    return STATUS_PENDING


async def process_queue(limit: int = 50) -> Dict[str, Any]:
    """Drain due deliveries once. Safe to call from a route or a cron job."""
    pending: List[Dict[str, Any]] = db.claim_pending(limit)
    outcome = {
        "processed": len(pending),
        "sent": 0,
        "failed": 0,
        "requeued": 0,
        "cancelled": 0,
    }

    for delivery in pending:
        status = await deliver_one(delivery)
        if status == STATUS_SENT:
            outcome["sent"] += 1
        elif status == STATUS_FAILED:
            outcome["failed"] += 1
        elif status == STATUS_CANCELLED:
            outcome["cancelled"] += 1
        else:
            outcome["requeued"] += 1

    if outcome["processed"]:
        logger.info("queue processed: %s", outcome)
    return outcome
