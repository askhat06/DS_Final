from fastapi import FastAPI

from app.auth.router import router as auth_router
from app.booking.router import router as booking_router
from app.catalog.admin import router as admin_router
from app.catalog.search import router as search_router
from app.core.errors import register_exception_handlers
from app.notifications.router import router as notifications_router
from app.payments.router import router as payments_router

app = FastAPI(title="Intercity Bus Ticketing API")
register_exception_handlers(app)
app.include_router(auth_router)
app.include_router(booking_router)
app.include_router(payments_router)
app.include_router(notifications_router)
app.include_router(admin_router)
app.include_router(search_router)


@app.get("/health")
async def health():
    return {"status": "ok"}
