"""FastAPI application factory and process-local service ownership."""

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from swift_ocr import __version__
from swift_ocr.api.exceptions import register_exception_handlers
from swift_ocr.api.router import api_router
from swift_ocr.config import Settings, get_settings
from swift_ocr.services import OCRService, PDFService


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings or get_settings()
        logging.getLogger("swift_ocr").setLevel(logging.DEBUG if config.debug else logging.INFO)
        async with AsyncExitStack() as stack:
            app.state.settings = config
            app.state.pdf = PDFService(config)
            stack.push_async_callback(app.state.pdf.close)
            app.state.ocr = OCRService(config)
            stack.push_async_callback(app.state.ocr.close)
            yield

    app = FastAPI(
        title="api-llm-ocr API",
        description="Convert PDF documents to Markdown using a vision deployment.",
        version=__version__,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_exception_handlers(app)
    app.include_router(api_router)
    return app


app = create_app()
