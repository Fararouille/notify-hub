"""
Tiny mustache-style template renderer.

Supports ``{{ field }}`` and dotted paths (``{{ booking.client_name }}``).
Unknown fields render as an empty string so a typo never leaks a raw
placeholder into a customer-facing message.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

_PATTERN = re.compile(r"\{\{\s*([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)\s*\}\}")


def _lookup(context: Any, path: str) -> Any:
    """Walk a dotted path through nested dicts / objects. Returns None on miss."""
    current = context
    for part in path.split("."):
        if current is None:
            return None
        if isinstance(current, Mapping):
            current = current.get(part)
        elif isinstance(current, (list, tuple)):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            current = getattr(current, part, None)
    return current


def render(template: str | None, context: Mapping[str, Any] | None) -> str:
    """Substitute ``{{ field }}`` placeholders. Missing fields become ''."""
    if not template:
        return ""
    context = context or {}

    def _replace(match: re.Match) -> str:
        value = _lookup(context, match.group(1))
        if value is None:
            return ""
        if isinstance(value, bool):
            return "yes" if value else "no"
        return str(value)

    return _PATTERN.sub(_replace, template)


def find_fields(template: str | None) -> list[str]:
    """Return the placeholder names used by a template (for validation/docs)."""
    if not template:
        return []
    return _PATTERN.findall(template)
