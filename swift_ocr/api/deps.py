"""Request dependencies backed by the current application's lifespan."""

from typing import Annotated

from fastapi import Depends, Request

from swift_ocr.config import Settings
from swift_ocr.services import OCRService, PDFService


async def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_pdf_service(request: Request) -> PDFService:
    service: PDFService = request.app.state.pdf
    return service


async def get_ocr_service(request: Request) -> OCRService:
    service: OCRService = request.app.state.ocr
    return service


SettingsDep = Annotated[Settings, Depends(get_settings)]
PDFServiceDep = Annotated[PDFService, Depends(get_pdf_service)]
OCRServiceDep = Annotated[OCRService, Depends(get_ocr_service)]
