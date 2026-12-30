"""Expose only application-defined details, never upstream bodies, URLs or inputs."""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from swift_ocr.core.exceptions import ApiLlmOcrError

logger = logging.getLogger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiLlmOcrError)
    async def application_error(_request: Request, exc: ApiLlmOcrError) -> JSONResponse:
        logger.warning("%s (%d)", type(exc).__name__, exc.status_code)
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(Exception)
    async def unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unexpected failure: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "An unexpected error occurred. Please try again later."},
        )
