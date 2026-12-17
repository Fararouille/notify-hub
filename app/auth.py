"""
Optional API key protection for Notify Hub.

Set API_KEY in .env to require an X-API-Key header on every request.
Leave it empty (the default) to run open in development.
"""
from fastapi import Header, HTTPException

from app.config import settings


async def require_api_key(x_api_key: str = Header(default="")) -> None:
    """FastAPI dependency that rejects requests with a bad or missing key."""
    if not settings.api_key:
        return  # open mode, no key configured
    if x_api_key != settings.api_key:
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing X-API-Key header",
            headers={"WWW-Authenticate": "ApiKey"},
        )
