"""
Pydantic models for Notify Hub
"""
import re
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.templates import find_fields


class Channel(str, Enum):
    webhook = "webhook"
    email = "email"
    log = "log"


class WebhookFormat(str, Enum):
    json = "json"
    discord = "discord"
    slack = "slack"


class DeliveryStatus(str, Enum):
    pending = "pending"
    sent = "sent"
    failed = "failed"
    cancelled = "cancelled"


_EVENT_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------------------
# Subscriptions
# ---------------------------------------------------------------------------

class SubscriptionCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120, examples=["Slack alerts"])
    channel: Channel
    target: str = Field(
        ...,
        max_length=500,
        examples=["https://discord.com/api/webhooks/123/abc"],
        description="Webhook URL, email address, or a label for the log channel",
    )
    events: List[str] = Field(
        default_factory=lambda: ["*"],
        description="Event patterns to receive, e.g. ['booking.*', 'payment.received']. Use ['*'] for everything.",
        examples=[["booking.created", "payment.received"]],
    )
    webhook_format: WebhookFormat = Field(
        default=WebhookFormat.json,
        description="Payload shape for webhook channels (ignored for other channels)",
    )
    subject_template: Optional[str] = Field(
        default=None,
        max_length=300,
        description="Optional subject template, e.g. 'New booking {{booking_ref}}'",
    )
    body_template: Optional[str] = Field(
        default=None,
        max_length=5000,
        description="Optional body template. {{field}} placeholders are filled from the event data.",
    )
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name cannot be blank")
        return cleaned

    @field_validator("events")
    @classmethod
    def normalise_events(cls, value: List[str]) -> List[str]:
        cleaned = [e.strip().lower() for e in value if e and e.strip()]
        if not cleaned:
            raise ValueError("at least one event pattern is required")
        for pattern in cleaned:
            if pattern != "*" and not _EVENT_RE.match(pattern.replace("*", "x")):
                raise ValueError(
                    f"invalid event pattern '{pattern}' - use letters, digits, '.', '_' or '-'"
                )
        return cleaned

    @field_validator("target")
    @classmethod
    def strip_target(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("target cannot be blank")
        return cleaned

    @model_validator(mode="after")
    def validate_target_for_channel(self) -> "SubscriptionCreate":
        if self.channel == Channel.webhook:
            if not self.target.lower().startswith(("http://", "https://")):
                raise ValueError("webhook target must be an http:// or https:// URL")
        elif self.channel == Channel.email:
            if not _EMAIL_RE.match(self.target):
                raise ValueError("email target must be a valid address like name@example.com")
        return self


class SubscriptionUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    target: Optional[str] = Field(default=None, max_length=500)
    events: Optional[List[str]] = None
    subject_template: Optional[str] = Field(default=None, max_length=300)
    body_template: Optional[str] = Field(default=None, max_length=5000)
    enabled: Optional[bool] = None

    @field_validator("events")
    @classmethod
    def normalise_events(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return None
        cleaned = [e.strip().lower() for e in value if e and e.strip()]
        if not cleaned:
            raise ValueError("at least one event pattern is required")
        return cleaned


class SubscriptionOut(BaseModel):
    id: int
    name: str
    channel: Channel
    events: List[str]
    target: str
    webhook_format: WebhookFormat
    subject_template: Optional[str] = None
    body_template: Optional[str] = None
    enabled: bool
    created_at: str
    placeholders: List[str] = Field(
        default_factory=list, description="Placeholder fields used by the templates"
    )


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

class NotifyRequest(BaseModel):
    event: str = Field(
        ...,
        pattern=r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$",
        max_length=80,
        examples=["booking.created"],
    )
    data: Dict[str, Any] = Field(
        default_factory=dict,
        examples=[{"booking_ref": "MT-2026-0042", "client_name": "Claire Martin", "total": 2029}],
    )
    subject: Optional[str] = Field(default=None, max_length=300, description="Override the default subject")
    body: Optional[str] = Field(default=None, max_length=5000, description="Override the default body")
    subscription_ids: Optional[List[int]] = Field(
        default=None, description="Send only to these subscriptions (default: every match)"
    )


class NotifyResponse(BaseModel):
    accepted: int
    matched_subscriptions: List[int]
    delivery_ids: List[int]


class DeliveryOut(BaseModel):
    id: int
    subscription_id: Optional[int] = Field(
        default=None, description="Null once the subscription has been deleted"
    )
    subscription_name: Optional[str] = None
    channel: Optional[str] = None
    event: str
    subject: str
    body: str
    data: Dict[str, Any] = Field(default_factory=dict)
    status: DeliveryStatus
    attempts: int
    detail: Optional[str] = Field(
        default=None, description="Message from the most recent attempt (success or failure)"
    )
    sent_subject: Optional[str] = Field(
        default=None, description="Exact subject sent to the channel (after template rendering)"
    )
    sent_body: Optional[str] = Field(
        default=None, description="Exact body sent to the channel (after template rendering)"
    )
    next_attempt_at: Optional[str] = None
    created_at: str
    sent_at: Optional[str] = None


class DeliveryListOut(BaseModel):
    total: int
    limit: int
    offset: int
    items: List[DeliveryOut]


class ProcessResponse(BaseModel):
    processed: int
    sent: int
    failed: int
    requeued: int
    cancelled: int


class StatsOut(BaseModel):
    subscriptions: int
    enabled_subscriptions: int
    deliveries: Dict[str, int]


class HealthCheck(BaseModel):
    status: str
    service: str
    version: str
    stats: StatsOut
    database: str
    worker_enabled: bool
    dry_run: bool
