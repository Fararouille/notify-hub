"""
Main FastAPI application
Notify Hub
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import asyncio
import logging
import sys
from pathlib import Path

API_DIR = Path(__file__).resolve().parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.config import settings
from app.database import db
from app.models import HealthCheck
from app.routes import notify, subscriptions
from app.worker import process_queue

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)


async def _worker_loop() -> None:
    """Background loop that drains the delivery queue on an interval."""
    while True:
        await asyncio.sleep(settings.worker_interval)
        try:
            outcome = await process_queue()
            if outcome["processed"]:
                logger.info(
                    "worker: processed=%(processed)s sent=%(sent)s "
                    "failed=%(failed)s requeued=%(requeued)s", outcome
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the loop must survive a bad tick
            logger.exception("worker tick failed")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Start the schema and (optionally) the background delivery worker."""
    logger.info("Starting %s v%s...", settings.api_title, settings.api_version)
    db.init_db()
    logger.info("API Docs:   http://localhost:%s/docs", settings.port)
    logger.info("Auth:       %s", "API key required" if settings.api_key else "OPEN (no API_KEY set)")
    logger.info("Worker:     %s", "enabled" if settings.worker_enabled else "disabled")
    logger.info("Dry run:    %s", "ON - no real messages are sent" if settings.dry_run else "off")

    task = None
    if settings.worker_enabled:
        task = asyncio.create_task(_worker_loop())

    yield

    if task is not None:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    db.close()


# Create FastAPI application
app = FastAPI(
    title=settings.api_title,
    version=settings.api_version,
    description=settings.api_description,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=settings.cors_allow_methods,
    allow_headers=settings.cors_allow_headers,
)

# Routes
app.include_router(subscriptions.router)
app.include_router(notify.router)


@app.get("/health", response_model=HealthCheck, tags=["System"])
def health() -> HealthCheck:
    """Liveness probe used by CI and uptime monitors."""
    return HealthCheck(
        status="ok",
        service=settings.api_title,
        version=settings.api_version,
        stats=db.stats(),
        database=settings.sqlite_path,
        worker_enabled=settings.worker_enabled,
        dry_run=settings.dry_run,
    )


@app.get("/", tags=["System"])
def root() -> dict:
    return {
        "service": settings.api_title,
        "version": settings.api_version,
        "docs": "/docs",
        "health": "/health",
        "subscriptions": "/subscriptions",
        "notify": "POST /notify",
        "deliveries": "/deliveries",
        "time": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.reload,
    )
