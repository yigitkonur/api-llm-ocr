"""Bounded, cookie-free PDF downloads over HTTP(S)."""

import asyncio
import ipaddress
import socket

import aiohttp
from yarl import URL

from swift_ocr.config import Settings
from swift_ocr.core.exceptions import LimitExceeded, PDFDownloadError


def public_socket(info: aiohttp.AddrInfoType) -> socket.socket:
    # Inspect the actual numeric destination passed to connect, including DNS
    # answers and redirect hops. A separate lookup before fetching can go stale.
    family, kind, protocol, _, address = info
    ip = ipaddress.ip_address(address[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise PermissionError("PDF URL must resolve to a public address")
    return socket.socket(family, kind, protocol)


class Downloader:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(
                socket_factory=None if settings.allow_private_urls else public_socket,
            ),
            cookie_jar=aiohttp.DummyCookieJar(),
            headers={"Accept-Encoding": "identity"},
            auto_decompress=False,
            trust_env=False,
        )

    async def fetch(self, url: str) -> bytes:
        try:
            async with asyncio.timeout(self.settings.pdf_download_timeout):
                return await self._fetch(URL(url))
        except TimeoutError:
            raise PDFDownloadError("Timeout while downloading PDF", status_code=504) from None
        except aiohttp.ClientConnectorError as exc:
            if isinstance(exc.os_error, PermissionError):
                raise PDFDownloadError("PDF URL must resolve to a public address") from None
            raise PDFDownloadError("Unable to connect to PDF host") from None
        except (ValueError, aiohttp.ClientError, OSError):
            raise PDFDownloadError("Unable to download PDF") from None

    async def _fetch(self, url: URL) -> bytes:
        limit = self.settings.max_pdf_bytes
        for _ in range(self.settings.pdf_max_redirects + 1):
            if url.scheme not in ("http", "https") or not url.host or url.user is not None:
                raise PDFDownloadError("Provide an HTTP(S) URL without credentials")
            async with self.session.get(url, allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if not location:
                        raise PDFDownloadError("Missing PDF redirect location")
                    url = url.join(URL(location))
                    continue
                if response.status != 200:
                    raise PDFDownloadError(f"PDF download returned HTTP {response.status}")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise PDFDownloadError("Compressed HTTP responses are unsupported")
                if response.content_length and response.content_length > limit:
                    raise LimitExceeded("PDF exceeds the byte limit")
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    if len(body) + len(chunk) > limit:
                        raise LimitExceeded("PDF exceeds the byte limit")
                    body.extend(chunk)
                return bytes(body)
        raise PDFDownloadError("Too many PDF redirects")
