"""
Sending and delivery-log routes.
"""
import json
from fnmatch import fnmatchcase
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_api_key
from app.database import db
from app.models import (
    DeliveryListOut,
    DeliveryOut,
    NotifyRequest,
    NotifyResponse,
    ProcessResponse,
)
from app.worker import process_queue

router = APIRouter(tags=["Notifications"], dependencies=[Depends(require_api_key)])


# ---------------------------------------------------------------------------
# Message defaults
# ---------------------------------------------------------------------------

def _format(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return "-"
    return str(value)


def _default_subject(event: str) -> str:
    title = event.replace(".", " ").replace("_", " ").title()
    return f"[Notify Hub] {title}"


def _default_body(event: str, data: Dict[str, Any]) -> str:
    if not data:
        return f"Event: {event}"
    return "\n".join(f"{key}: {_format(value)}" for key, value in data.items())


def _matches(event: str, patterns: List[str]) -> bool:
    """Glob match: '*' matches everything, 'booking.*' matches 'booking.created'."""
    return any(fnmatchcase(event, pattern) for pattern in patterns)


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

@router.post("/notify", response_model=NotifyResponse, status_code=202)
async def notify(payload: NotifyRequest, process: bool = Query(default=False)):
    """
    Queue an event for every enabled subscription that matches it.

    Returns `202 Accepted` with the queued delivery ids. Pass `?process=true`
    to drain the queue immediately instead of waiting for the worker.
    """
    subscriptions = db.list_subscriptions(enabled=True)

    if payload.subscription_ids is not None:
        wanted = set(payload.subscription_ids)
        subscriptions = [s for s in subscriptions if s["id"] in wanted]

    matched = [s for s in subscriptions if _matches(payload.event, s["events"])]

    subject = payload.subject or _default_subject(payload.event)
    body = payload.body or _default_body(payload.event, payload.data)

    created = db.create_deliveries(
        subscription_ids=[s["id"] for s in matched],
        event=payload.event,
        subject=subject,
        body=body,
        data=payload.data,
    )

    if process and created:
        await process_queue()

    return NotifyResponse(
        accepted=len(created),
        matched_subscriptions=[s["id"] for s in matched],
        delivery_ids=[d["id"] for d in created if d],
    )


@router.post("/deliveries/process", response_model=ProcessResponse)
async def process_deliveries(limit: int = Query(default=50, ge=1, le=500)):
    """Drain the queue now. Used by tests, cron jobs and the retry button."""
    return ProcessResponse(**await process_queue(limit=limit))


# ---------------------------------------------------------------------------
# Delivery log
# ---------------------------------------------------------------------------

@router.get("/deliveries", response_model=DeliveryListOut)
def list_deliveries(
    status: Optional[str] = Query(default=None, description="pending | sent | failed | cancelled"),
    event: Optional[str] = Query(default=None),
    subscription_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Inspect what was sent, what failed and what is waiting to retry."""
    return db.list_deliveries(
        status=status, event=event, subscription_id=subscription_id, limit=limit, offset=offset
    )


@router.get("/deliveries/{delivery_id}", response_model=DeliveryOut)
def get_delivery(delivery_id: int):
    delivery = db.get_delivery(delivery_id)
    if delivery is None:
        raise HTTPException(status_code=404, detail="Delivery not found")
    return delivery


@router.post("/deliveries/{delivery_id}/retry", response_model=DeliveryOut)
async def retry_delivery(delivery_id: int, process: bool = Query(default=False)):
    """Put a failed or cancelled delivery back on the queue."""
    delivery = db.requeue(delivery_id)
    if delivery is None:
        raise HTTPException(status_code=404, detail="Delivery not found")
    if process:
        await process_queue()
        delivery = db.get_delivery(delivery_id)
    return delivery
