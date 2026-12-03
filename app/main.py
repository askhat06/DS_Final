import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.auth.router import router as auth_router
from app.booking.router import router as booking_router
from app.catalog.admin import router as admin_router
from app.catalog.search import router as search_router
from app.core.config import get_settings
from app.core.db_errors import register_db_unavailable_handlers
from app.core.errors import register_exception_handlers
from app.notifications.router import router as notifications_router
from app.payments.gateway import close_gateway
from app.payments.router import router as payments_router
from app.workers.runner import Workers

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s [%(name)s] %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Each replica runs the API and the background workers (FR-10)."""
    settings = get_settings()
    workers = Workers(settings) if settings.workers_enabled else None
    if workers:
        workers.start()
    try:
        yield
    finally:
        if workers:
            await workers.stop()
        await close_gateway()


app = FastAPI(title="Intercity Bus Ticketing API", lifespan=lifespan)
register_exception_handlers(app)
register_db_unavailable_handlers(app)
app.include_router(auth_router)
app.include_router(booking_router)
app.include_router(payments_router)
app.include_router(notifications_router)
app.include_router(admin_router)
app.include_router(search_router)


@app.get("/health")
async def health():
    return {"status": "ok"}
