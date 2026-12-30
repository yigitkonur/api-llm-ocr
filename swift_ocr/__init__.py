"""LLM-powered PDF to Markdown converter."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

    from swift_ocr.config import Settings

__version__ = "2.0.0"
__author__ = "Yiğit Konur"
__license__ = "AGPL-3.0"


def create_app(settings: "Settings | None" = None) -> "FastAPI":
    # Keep spawned PDF workers from importing the web app and provider SDK.
    from swift_ocr.app import create_app as factory

    return factory(settings)


__all__ = ["create_app", "__version__"]
