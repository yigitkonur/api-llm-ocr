"""Server smoke test, including the real SDK, ASGI lifespan and spawned PDF workers."""

import asyncio
import os
import signal
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
from conftest import Peer


async def test_module_server(
    peer: Peer, unused_tcp_port_factory: Callable[[], int], tmp_path: Path
) -> None:
    port = unused_tcp_port_factory()
    (tmp_path / ".env").write_text(
        f"""HOST=127.0.0.1
PORT={port}
AZURE_OPENAI_ENDPOINT={peer.url}/openai/v1/
OPENAI_API_KEY=synthetic
OPENAI_DEPLOYMENT_ID=synthetic
ALLOW_PRIVATE_URLS=true
MAX_CONCURRENT_DOCUMENTS=1
MAX_CONCURRENT_PDF_CONVERSION=2
MAX_RETRIES=1
"""
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "swift_ocr",
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        async with (
            asyncio.timeout(45),
            httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                trust_env=False,
                timeout=20,
            ) as api,
        ):
            while process.returncode is None:
                try:
                    health = await api.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.05)
            else:
                raise AssertionError(f"Server exited at startup: {process.returncode}")
            assert health.json()["openai_configured"]
            uploaded = await api.post("/ocr", files={"file": ("test.pdf", peer.pdf)})
            form = await api.post("/ocr", data={"url": peer.url + "/redirect"})
            peer.release.clear()
            pending = asyncio.create_task(api.post("/ocr", json={"url": peer.url + "/slow"}))
            await asyncio.wait_for(peer.started.wait(), 3)
            try:
                # The peer holds the PDF until health and backpressure have responded.
                async with asyncio.timeout(1):
                    assert (await api.get("/health")).json()["status"] == "healthy"
                    assert (await api.post("/ocr", json={"url": peer.url})).status_code == 503
                    assert not pending.done()
            finally:
                peer.release.set()
            for result in [uploaded, form, await pending]:
                assert result.status_code == 200, result.text
                assert result.json()["text"] == "1\n\n2\n\n3"
                assert result.json()["status"] == "success"
                assert result.json()["pages_processed"] == 3
                assert result.json()["processing_time_ms"] >= 0
            assert len(peer.calls) == 9
            invalid = await api.post("/ocr", files={"file": ("bad.pdf", b"not a pdf")})
            assert invalid.status_code == 400 and "detail" in invalid.json()
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 10)
            except TimeoutError:
                process.kill()
                await process.wait()
                raise
    assert process.returncode in (0, -signal.SIGTERM)
    assert not list(tmp_path.glob("api_llm_ocr_*"))
