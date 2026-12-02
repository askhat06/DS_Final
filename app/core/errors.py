from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

EXCLUSION_VIOLATION = "23P01"


def pg_sqlstate(exc: IntegrityError) -> str | None:
    """SQLSTATE of the driver error wrapped by SQLAlchemy (asyncpg exposes `sqlstate`)."""
    orig = exc.orig
    for obj in (orig, getattr(orig, "__cause__", None)):
        for attr in ("sqlstate", "pgcode"):
            code = getattr(obj, attr, None)
            if code:
                return str(code)
    return None


async def integrity_error_handler(_: Request, exc: IntegrityError) -> JSONResponse:
    """Safety net: if the lock path ever misses a conflict, the DB exclusion constraint
    fires and the client still gets a clean 409 instead of a 500."""
    if pg_sqlstate(exc) == EXCLUSION_VIOLATION:
        return JSONResponse(
            status_code=409,
            content={"detail": {"code": "seat_unavailable",
                                "message": "Seat already taken for an overlapping segment"}},
        )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """422 -> 400 with per-field errors (project convention)."""
    errors = [
        {"field": ".".join(str(p) for p in e["loc"] if p != "body"), "message": e["msg"]}
        for e in exc.errors()
    ]
    return JSONResponse(status_code=400,
                        content={"detail": "Validation failed",
                                 "errors": jsonable_encoder(errors)})


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(IntegrityError, integrity_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
