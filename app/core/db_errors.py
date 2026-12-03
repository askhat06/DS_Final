"""PC side of PACELC: if PostgreSQL cannot be reached, answer 503 instead of guessing.

asyncpg surfaces a lost or refused connection as OSError (ConnectionRefusedError,
socket.gaierror, ...), or SQLAlchemy wraps it as OperationalError / InterfaceError.
Without a handler all of them end as a 500.
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError

DB_UNAVAILABLE_ERRORS = (OperationalError, InterfaceError, OSError)


async def db_unavailable_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=503, headers={"Retry-After": "2"},
        content={"detail": {"code": "database_unavailable",
                            "message": "Database is unavailable; retry later"}})


def register_db_unavailable_handlers(app: FastAPI) -> None:
    for exc_type in DB_UNAVAILABLE_ERRORS:
        app.add_exception_handler(exc_type, db_unavailable_handler)
