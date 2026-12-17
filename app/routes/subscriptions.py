"""
Subscription CRUD + test-send routes.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.auth import require_api_key
from app.database import db
from app.models import (
    SubscriptionCreate,
    SubscriptionOut,
    SubscriptionUpdate,
)
from app.templates import find_fields
from app.worker import process_queue

router = APIRouter(
    prefix="/subscriptions", tags=["Subscriptions"], dependencies=[Depends(require_api_key)]
)


def _to_out(sub: dict) -> SubscriptionOut:
    out = dict(sub)
    out["placeholders"] = sorted(
        set(find_fields(sub.get("subject_template"))) | set(find_fields(sub.get("body_template")))
    )
    return SubscriptionOut.model_validate(out)


@router.get("", response_model=list[SubscriptionOut])
def list_subscriptions(
    channel: Optional[str] = Query(default=None),
    enabled: Optional[bool] = Query(default=None),
):
    """List every subscription, optionally filtered by channel or enabled flag."""
    return [_to_out(s) for s in db.list_subscriptions(channel=channel, enabled=enabled)]


@router.post("", response_model=SubscriptionOut, status_code=201)
def create_subscription(payload: SubscriptionCreate):
    """Register a destination for events (webhook URL, email address or log label)."""
    values = payload.model_dump(mode="json")
    created = db.create_subscription(values)
    return _to_out(created)


@router.get("/{sub_id}", response_model=SubscriptionOut)
def get_subscription(sub_id: int):
    sub = db.get_subscription(sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Subscription not found")
    return _to_out(sub)


@router.patch("/{sub_id}", response_model=SubscriptionOut)
def update_subscription(sub_id: int, payload: SubscriptionUpdate):
    fields = payload.model_dump(mode="json", exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="No fields supplied")
    updated = db.update_subscription(sub_id, fields)
    if updated is None:
        raise HTTPException(status_code=404, detail="Subscription not found")
    return _to_out(updated)


@router.delete("/{sub_id}", status_code=204)
def delete_subscription(sub_id: int):
    """Remove a subscription (its delivery history is removed too)."""
    if not db.delete_subscription(sub_id):
        raise HTTPException(status_code=404, detail="Subscription not found")
    return Response(status_code=204)


@router.post("/{sub_id}/test", response_model=dict)
async def test_subscription(sub_id: int):
    """
    Fire a `system.test` event at this subscription right now.

    The queue is drained synchronously so the response tells you immediately
    whether the channel accepted the message.
    """
    sub = db.get_subscription(sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Subscription not found")

    created = db.create_deliveries(
        subscription_ids=[sub_id],
        event="system.test",
        subject="Test notification from Notify Hub",
        body=(
            "This is a test message.\n"
            f"Channel: {sub['channel']}\n"
            f"Target:  {sub['target']}\n"
            "If you can read this, the connection works."
        ),
        data={"test": True, "subscription": sub["name"], "channel": sub["channel"]},
    )
    queue = await process_queue()
    delivery = db.get_delivery(created[0]["id"]) if created else None
    return {"delivery": delivery, "queue": queue}
