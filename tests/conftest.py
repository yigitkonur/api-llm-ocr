"""Real PDF bytes and a loopback HTTP peer for the downloader and OpenAI SDK."""

import asyncio
import base64
import os
import struct
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pymupdf
import pytest
from aiohttp import web

from swift_ocr.config import Settings


def make_pdf(pages: int = 1, *, encrypted: bool = False) -> bytes:
    with pymupdf.open() as doc:
        for i in range(1, pages + 1):
            page = doc.new_page(width=100 + i, height=100)
            page.insert_text((10, 25), f"Page {i}")
        if encrypted:
            return bytes(
                doc.tobytes(
                    encryption=pymupdf.PDF_ENCRYPT_AES_256,  # type: ignore[attr-defined]
                    user_pw="fixture",
                    owner_pw="fixture",
                )
            )
        return bytes(doc.tobytes())


class Peer:
    def __init__(self, port: int) -> None:
        self.url = f"http://127.0.0.1:{port}"
        self.pdf = make_pdf(3)
        self.calls: list[list[int]] = []
        self.paths: list[str] = []
        self.downloads = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.mode = "ok"
        self.finished: list[int] = []

    async def download(self, request: web.Request) -> web.StreamResponse:
        self.downloads += 1
        if request.path == "/slow":
            self.started.set()
            await asyncio.wait_for(self.release.wait(), 5)
        if request.path == "/redirect":
            raise web.HTTPFound(location="/file")
        if request.path == "/loop":
            raise web.HTTPFound(location="/loop")
        if request.path == "/chunked":
            stream = web.StreamResponse()
            await stream.prepare(request)
            await stream.write(self.pdf)
            await stream.write(b"x" * 5000)
            return stream
        return web.Response(body=self.pdf)

    async def model(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.paths.append(request.path_qs)
        assert body["model"] == "synthetic"
        assert "temperature" not in body and "top_p" not in body
        legacy = "messages" in body
        if legacy:
            content = body["messages"][-1]["content"]
        else:
            assert request.path == "/openai/v1/responses"
            assert body["store"] is False
            content = body["input"][0]["content"]
        pages = []
        for label, image in zip(content[::2], content[1::2], strict=True):
            page = int(label["text"].split()[1].rstrip(":"))
            encoded = image["image_url"]["url"] if legacy else image["image_url"]
            png = base64.b64decode(encoded.removeprefix("data:image/png;base64,"), validate=True)
            assert png.startswith(b"\x89PNG")
            # Validate actual rendered page order, not only the supplied labels.
            assert struct.unpack(">II", png[16:24]) == ((100 + page) * 2, 200)
            pages.append(page)
        self.calls.append(pages)
        if self.mode == "delay" and pages[0] == 1:
            await asyncio.wait_for(self.release.wait(), 5)
        elif self.mode == "timeout":
            await asyncio.sleep(0.5)
        elif self.mode in ("retry", "retry-fallback") and len(self.calls) == 1:
            milliseconds = "5" if self.mode == "retry" else "malformed"
            return web.json_response(
                {}, status=429, headers={"retry-after-ms": milliseconds, "Retry-After": "121"}
            )
        elif self.mode.isdigit():
            return web.json_response(
                {"error": {"message": "sensitive 429 marker"}}, status=int(self.mode)
            )
        self.finished.append(pages[0])
        self.release.set()
        text = ", ".join(str(i) for i in pages)
        truncated = self.mode == "truncated"
        if legacy:
            return web.json_response(
                {
                    "choices": [
                        {
                            "finish_reason": "length" if truncated else "stop",
                            "message": {"role": "assistant", "content": text},
                        }
                    ]
                }
            )
        return web.json_response(
            {
                "object": "response",
                "status": "incomplete" if truncated else "completed",
                "incomplete_details": {"reason": "max_output_tokens"} if truncated else None,
                "error": None,
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "phase": "commentary",
                        "content": [
                            {"type": "output_text", "text": "Reading pages", "annotations": []}
                        ],
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}],
                    },
                ],
            }
        )


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.lower() in Settings.model_fields or key.startswith(("AZURE_OPENAI_", "OPENAI_")):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


@pytest.fixture
async def peer(unused_tcp_port: int) -> AsyncIterator[Peer]:
    fixture = Peer(unused_tcp_port)
    app = web.Application()
    app.router.add_post("/{path:.*}", fixture.model)
    app.router.add_get("/{path:.*}", fixture.download)
    runner = web.AppRunner(app, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    try:
        yield fixture
    finally:
        fixture.release.set()
        await runner.cleanup()
