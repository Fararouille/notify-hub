"""
Channel senders: log, webhook and email.

Every sender returns a ChannelResult so the worker can decide whether to
retry. Nothing here raises - transport problems are reported as failures.
"""
from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage
from typing import Any, Dict, NamedTuple

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

CHANNELS = ("log", "webhook", "email")
WEBHOOK_FORMATS = ("json", "discord", "slack")

# Discord hard-limits a message content field to 2000 characters.
DISCORD_LIMIT = 2000


class ChannelResult(NamedTuple):
    ok: bool
    detail: str


def build_payload(
    subscription: Dict[str, Any],
    event: str,
    subject: str,
    body: str,
    data: Dict[str, Any],
    delivery_id: int,
) -> Dict[str, Any]:
    """The JSON body posted to a webhook."""
    return {
        "delivery_id": delivery_id,
        "event": event,
        "subject": subject,
        "body": body,
        "data": data or {},
        "subscription": {
            "id": subscription.get("id"),
            "name": subscription.get("name"),
            "channel": subscription.get("channel"),
        },
    }


# ---------------------------------------------------------------------------
# log
# ---------------------------------------------------------------------------

def send_log(subject: str, body: str, event: str) -> ChannelResult:
    logger.info("[log channel] %s | %s", event, subject)
    for line in (body or "").splitlines():
        logger.info("    %s", line)
    return ChannelResult(True, "written to application log")


# ---------------------------------------------------------------------------
# webhook
# ---------------------------------------------------------------------------

def _format_webhook(fmt: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    subject = payload.get("subject", "")
    body = payload.get("body", "")
    if fmt == "discord":
        content = f"**{subject}**\n{body}"[:DISCORD_LIMIT]
        return {"content": content, "username": payload["subscription"]["name"] or "Notify Hub"}
    if fmt == "slack":
        return {"text": f"*{subject}*\n{body}"}
    return payload


async def send_webhook(
    subscription: Dict[str, Any],
    event: str,
    subject: str,
    body: str,
    data: Dict[str, Any],
    delivery_id: int,
) -> ChannelResult:
    if settings.dry_run:
        return ChannelResult(True, f"dry run - would POST to {subscription['target']}")

    payload = build_payload(subscription, event, subject, body, data, delivery_id)
    formatted = _format_webhook(subscription.get("webhook_format") or "json", payload)
    url = subscription["target"]

    try:
        async with httpx.AsyncClient(timeout=settings.webhook_timeout) as client:
            response = await client.post(
                url,
                json=formatted,
                headers={"User-Agent": f"NotifyHub/{settings.api_version}"},
            )
    except httpx.TimeoutException:
        return ChannelResult(False, f"webhook timed out after {settings.webhook_timeout}s")
    except httpx.HTTPError as exc:
        return ChannelResult(False, f"webhook request failed: {type(exc).__name__}: {exc}")

    if 200 <= response.status_code < 300:
        return ChannelResult(True, f"webhook responded {response.status_code}")

    snippet = (response.text or "")[:200]
    return ChannelResult(False, f"webhook responded {response.status_code}: {snippet}")


# ---------------------------------------------------------------------------
# email
# ---------------------------------------------------------------------------

def _send_email_sync(
    subscription: Dict[str, Any], subject: str, body: str, delivery_id: int
) -> ChannelResult:
    if not settings.smtp_enabled:
        return ChannelResult(False, "email channel disabled - set SMTP_ENABLED=true")
    if not settings.smtp_host:
        return ChannelResult(False, "SMTP_HOST is not configured")

    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = subscription["target"]
    message["Subject"] = subject
    message.set_content(body)
    message["X-Delivery-Id"] = str(delivery_id)

    try:
        if settings.smtp_ssl:
            with smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout
            ) as smtp:
                if settings.smtp_user:
                    smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(
                settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout
            ) as smtp:
                if settings.smtp_starttls:
                    smtp.starttls()
                if settings.smtp_user:
                    smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.send_message(message)
    except smtplib.SMTPAuthenticationError:
        return ChannelResult(False, "SMTP authentication failed - check SMTP_USER/SMTP_PASSWORD")
    except smtplib.SMTPRecipientsRefused as exc:
        return ChannelResult(False, f"recipient refused: {exc.recipients}")
    except (smtplib.SMTPException, OSError) as exc:
        return ChannelResult(False, f"SMTP error: {type(exc).__name__}: {exc}")

    return ChannelResult(True, f"email accepted for {subscription['target']}")


async def send_email(
    subscription: Dict[str, Any], subject: str, body: str, delivery_id: int
) -> ChannelResult:
    if settings.dry_run:
        return ChannelResult(True, f"dry run - would email {subscription['target']}")
    # smtplib is blocking - keep the event loop free
    return await asyncio.to_thread(_send_email_sync, subscription, subject, body, delivery_id)


# ---------------------------------------------------------------------------
# dispatcher
# ---------------------------------------------------------------------------

async def send(
    subscription: Dict[str, Any],
    event: str,
    subject: str,
    body: str,
    data: Dict[str, Any],
    delivery_id: int,
) -> ChannelResult:
    """Send one message through the subscription's channel. Never raises."""
    channel = subscription.get("channel")

    try:
        if channel == "log":
            if settings.dry_run:
                return ChannelResult(True, "dry run - would write to log")
            return send_log(subject, body, event)

        if channel == "webhook":
            return await send_webhook(subscription, event, subject, body, data, delivery_id)

        if channel == "email":
            return await send_email(subscription, subject, body, delivery_id)

        return ChannelResult(False, f"unknown channel '{channel}'")
    except Exception as exc:  # noqa: BLE001 - a channel must never crash the worker
        logger.exception("channel %s blew up", channel)
        return ChannelResult(False, f"unexpected error: {type(exc).__name__}: {exc}")
