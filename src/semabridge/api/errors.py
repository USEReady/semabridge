"""Global API exception mapping: domain errors become stable HTTP statuses, internals never leak."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from semabridge.spi.registry import UnknownEndpointError
from semabridge.store import AccessDeniedError, NotFoundError, ProjectRunActiveError, RunNotClaimableError

logger = logging.getLogger(__name__)

GENERIC_500_DETAIL = "Internal server error. The failure was logged; contact your administrator with the request time."

# Errors whose status is decided by the global handlers below; never re-wrapped by routes.
MAPPED_DOMAIN_ERRORS: tuple[type[BaseException], ...] = (
    AccessDeniedError,
    NotFoundError,
    UnknownEndpointError,
    ProjectRunActiveError,
    RunNotClaimableError,
)


def _detail(exc: BaseException) -> str:
    return str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)


def _json(status: int, exc: BaseException) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": _detail(exc)})


async def _forbidden(_: Request, exc: Exception) -> JSONResponse:
    return _json(403, exc)


async def _not_found(_: Request, exc: Exception) -> JSONResponse:
    return _json(404, exc)


async def _conflict(_: Request, exc: Exception) -> JSONResponse:
    return _json(409, exc)


async def _bad_request(_: Request, exc: Exception) -> JSONResponse:
    return _json(400, exc)


async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": GENERIC_500_DETAIL})


def install_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AccessDeniedError, _forbidden)
    app.add_exception_handler(NotFoundError, _not_found)
    app.add_exception_handler(UnknownEndpointError, _not_found)
    app.add_exception_handler(ProjectRunActiveError, _conflict)
    app.add_exception_handler(RunNotClaimableError, _conflict)
    app.add_exception_handler(ValueError, _bad_request)
    app.add_exception_handler(Exception, _unexpected)


@contextmanager
def external_errors_as_400(operation: str) -> Iterator[None]:
    """For routes that drive external systems (warehouses, BI services, LLMs) or execute runs.

    Their failures are arbitrary driver/SDK error types whose message is what the user must see
    (and runs already record it on the run row), so they become 400 with the message; the
    domain errors in ``MAPPED_DOMAIN_ERRORS`` keep their global status (403/404/409).
    """
    try:
        yield
    except (*MAPPED_DOMAIN_ERRORS, HTTPException):
        raise
    except Exception as exc:  # external SDKs raise heterogeneous error types
        logger.warning("%s failed: %s", operation, exc)
        raise HTTPException(status_code=400, detail=_detail(exc)) from exc
