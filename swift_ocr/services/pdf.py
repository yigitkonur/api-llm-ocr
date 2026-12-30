"""Preflight and render PDFs in a shared pool of single-threaded processes."""

import asyncio
import multiprocessing
import tempfile
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ProcessPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TypeVar

from swift_ocr.config import Settings
from swift_ocr.core.exceptions import (
    ApiLlmOcrError,
    LimitExceeded,
    PDFConversionError,
    ValidationError,
)
from swift_ocr.core.render import inspect_pdf, render_pages
from swift_ocr.schemas import PageImage
from swift_ocr.services.download import Downloader

T = TypeVar("T")


async def _finish_before_cleanup(future: asyncio.Future[T]) -> T:
    # Cancelling an asyncio wrapper cannot interrupt a running native render.
    # Keep the file open until the worker has finished with its path.
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        await asyncio.gather(future, return_exceptions=True)
        raise


class PDFService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.documents = asyncio.Semaphore(settings.max_concurrent_documents)
        self.pool = ProcessPoolExecutor(
            max_workers=settings.max_concurrent_pdf_conversion,
            mp_context=multiprocessing.get_context("spawn"),
        )
        self.downloader = Downloader(settings)

    async def download_pdf(self, url: str) -> bytes:
        return await self.downloader.fetch(url)

    async def _run(self, function: Callable[..., T], *args: object) -> T:
        try:
            future = asyncio.get_running_loop().run_in_executor(self.pool, function, *args)
            return await _finish_before_cleanup(future)
        except ApiLlmOcrError:
            raise
        except Exception:
            raise PDFConversionError("PDF conversion failed") from None

    @asynccontextmanager
    async def document(self, data: bytes) -> AsyncIterator[tuple[str, int]]:
        if len(data) > self.settings.max_pdf_bytes:
            raise LimitExceeded("PDF exceeds the byte limit")
        if not data.startswith(b"%PDF-"):
            raise ValidationError("Expected a PDF document")
        # Share only the path between render jobs, never pickle a whole PDF per page.
        with tempfile.TemporaryDirectory(prefix="api_llm_ocr_") as directory:
            path = Path(directory) / "input.pdf"
            await _finish_before_cleanup(
                asyncio.create_task(asyncio.to_thread(path.write_bytes, data))
            )
            count = await self._run(
                inspect_pdf,
                str(path),
                self.settings.pdf_zoom_factor,
                self.settings.max_pdf_pages,
                self.settings.max_page_pixels,
            )
            yield str(path), count

    async def render(self, path: str, pages: range) -> list[PageImage]:
        return await self._run(render_pages, path, pages, self.settings.pdf_zoom_factor)

    async def close(self) -> None:
        try:
            await self.downloader.session.close()
        finally:
            await asyncio.to_thread(self.pool.shutdown, wait=True, cancel_futures=True)
