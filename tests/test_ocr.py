import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Peer, make_pdf

from swift_ocr import create_app
from swift_ocr.config import Settings
from swift_ocr.core.exceptions import RateLimitError
from swift_ocr.schemas import PageImage
from swift_ocr.services import OCRService


def config(peer: Peer, **options: Any) -> Settings:
    return Settings(
        openai_api_key="synthetic",
        openai_deployment_id="synthetic",
        azure_openai_endpoint=peer.url,
        max_retries=options.pop("max_retries", 1),
        max_concurrent_pdf_conversion=1,
        **options,
    )


@asynccontextmanager
async def client(peer: Peer, **options: Any) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(config(peer, **options))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=peer.url,
        ) as session,
    ):
        yield session
    assert app.state.pdf.downloader.session.closed
    assert app.state.ocr.client.is_closed()
    assert not list(Path.cwd().glob("api_llm_ocr_*"))


async def test_upload_orders_batches_and_closes(peer: Peer) -> None:
    peer.mode = "delay"
    async with client(peer, batch_size=2) as api:
        result = await api.post("/ocr", files={"file": ("test.pdf", peer.pdf)})
        assert result.status_code == 200, result.text
        assert result.json()["text"] == "1, 2\n\n3"
        assert result.json()["pages_processed"] == 3
        assert peer.finished == [3, 1]
        assert not list(Path.cwd().glob("api_llm_ocr_*"))
        assert (await api.get("/")).json()["status"] == "healthy"


async def test_bad_requests_and_preflight(peer: Peer) -> None:
    async with client(peer, max_pdf_bytes=4000, max_pdf_pages=2, max_page_pixels=40800) as api:
        for data, expected in [
            (b"", 400),
            (b"fake", 400),
            (b"%PDF-broken", 400),
            (make_pdf(encrypted=True), 400),
            (peer.pdf, 413),
            (b"x" * 4001, 413),
            (b"x" * 75000, 413),
        ]:
            response = await api.post("/ocr", files={"file": ("bad.pdf", data)})
            assert response.status_code == expected, response.text
            assert "detail" in response.json()
        assert (await api.post("/ocr")).status_code == 400
        assert (
            await api.post("/ocr", files={"file": ("a.pdf", peer.pdf)}, data={"url": peer.url})
        ).status_code == 400
        assert (await api.post("/ocr", json={"url": "ftp://invalid"})).status_code == 422
        assert (
            await api.post("/ocr", content="{", headers={"content-type": "application/json"})
        ).status_code == 422
    async with client(peer, max_page_pixels=40800) as api:
        result = await api.post("/ocr", files={"file": ("a.pdf", peer.pdf)})
        assert result.status_code == 413 and "pixel" in result.text
    assert not peer.calls and not peer.downloads


async def test_default_refuses_private_and_credentials(peer: Peer) -> None:
    async with client(peer) as api:
        for url in [
            peer.url,
            peer.url.replace("127.0.0.1", "localhost"),
            peer.url.replace("//", "//test:marker@"),
        ]:
            result = await api.post("/ocr", json={"url": url})
            assert result.status_code == 400, result.text
            assert "marker" not in result.text
    assert not peer.downloads


async def test_download_bounds_and_deadline(peer: Peer) -> None:
    async with client(
        peer,
        allow_private_urls=True,
        max_pdf_bytes=3000,
        pdf_max_redirects=1,
        pdf_download_timeout=0.2,
    ) as api:
        for path, status in [("/chunked", 413), ("/loop", 400), ("/slow", 504)]:
            result = await api.post("/ocr", json={"url": peer.url + path})
            assert result.status_code == status, result.text
        peer.release.set()
        assert peer.downloads == 4
        assert not peer.calls


async def test_provider_statuses_and_attempts(peer: Peer) -> None:
    async with client(peer, max_retries=2, retry_base_delay=0.1, ocr_timeout=0.3) as api:
        for mode, status, attempts in [
            ("429", 429, 2),
            ("400", 502, 1),
            ("truncated", 502, 1),
            ("timeout", 504, 2),
            ("retry", 200, 2),
            ("retry-fallback", 429, 1),
        ]:
            peer.mode = mode
            peer.calls.clear()
            result = await api.post("/ocr", files={"file": ("test.pdf", make_pdf())})
            assert result.status_code == status, (mode, result.text)
            assert len(peer.calls) == attempts, mode
            assert "sensitive" not in result.text
            if status != 200:
                assert "detail" in result.json()
            assert not list(Path.cwd().glob("api_llm_ocr_*"))


async def test_dated_azure_deployments(peer: Peer) -> None:
    async with client(peer, openai_api_version="2024-10-21") as api:
        for mode, status in [("ok", 200), ("truncated", 502)]:
            peer.mode = mode
            result = await api.post("/ocr", files={"file": ("test.pdf", make_pdf())})
            assert result.status_code == status, result.text
            assert (
                peer.paths[-1]
                == "/openai/deployments/synthetic/chat/completions?api-version=2024-10-21"
            )


async def test_failure_drains_workers_and_limits_rendering(
    peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = OCRService(config(peer, max_concurrent_ocr_requests=2))
    rendered: list[int] = []
    active = 0
    peak = 0
    ready = asyncio.Event()
    cancelled = asyncio.Event()

    async def render(indices: range) -> list[PageImage]:
        rendered.extend(indices)
        return [PageImage(page_number=indices.start + 1, data_url="synthetic")]

    async def fail(pages: list[PageImage]) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            if pages[0].page_number == 1:
                await ready.wait()
                raise RateLimitError()
            ready.set()
            try:
                await asyncio.Future()
                return ""
            except asyncio.CancelledError:
                cancelled.set()
                raise
        finally:
            active -= 1

    monkeypatch.setattr(service, "_process_batch", fail)
    try:
        async with asyncio.timeout(3):
            with pytest.raises(RateLimitError):
                await service.process_document(100, render)
        assert rendered == [0, 1] and peak == 2 and active == 0 and cancelled.is_set()
    finally:
        await service.close()


async def test_documents_share_one_batch_budget(
    peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = OCRService(config(peer, max_concurrent_ocr_requests=1))
    entered = asyncio.Event()
    release = asyncio.Event()
    renders: list[int] = []

    async def render(indices: range) -> list[PageImage]:
        renders.append(indices.start)
        return [PageImage(page_number=1, data_url="synthetic")]

    async def hold(_pages: list[PageImage]) -> str:
        entered.set()
        await release.wait()
        return "complete"

    monkeypatch.setattr(service, "_process_batch", hold)
    try:
        async with asyncio.timeout(3), asyncio.TaskGroup() as group:
            first = group.create_task(service.process_document(1, render))
            await entered.wait()
            second = group.create_task(service.process_document(1, render))
            await asyncio.sleep(0)
            assert renders == [0]
            release.set()
        assert first.result() == second.result() == "complete"
        assert renders == [0, 0]
    finally:
        await service.close()
