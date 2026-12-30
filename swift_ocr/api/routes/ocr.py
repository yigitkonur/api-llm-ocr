"""Accept one bounded PDF upload or URL, then stream batches through OCR."""

import time
from functools import partial

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError as SchemaError
from starlette.datastructures import UploadFile
from starlette.types import Message

from swift_ocr.api.deps import OCRServiceDep, PDFServiceDep
from swift_ocr.core.exceptions import LimitExceeded, ValidationError
from swift_ocr.schemas import OCRRequest, OCRResponse, OCRStatus
from swift_ocr.services import PDFService

router = APIRouter()
FORM_OVERHEAD = 64 * 1024
URL_SCHEMA = OCRRequest.model_json_schema()
URL_SCHEMA["required"] = ["url"]


@router.post(
    "/ocr",
    response_model=OCRResponse,
    summary="Extract Text from PDF",
    description="Provide either a PDF upload or an HTTP(S) PDF URL.",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": URL_SCHEMA},
                "application/x-www-form-urlencoded": {"schema": URL_SCHEMA},
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "url": {"type": "string", "format": "uri"},
                        },
                        "oneOf": [{"required": ["file"]}, {"required": ["url"]}],
                    }
                },
            },
        }
    },
    responses={
        400: {"description": "Invalid PDF, input or download"},
        413: {"description": "Document exceeds processing limits"},
        422: {"description": "Invalid JSON or URL"},
        429: {"description": "OCR rate limit exceeded"},
        500: {"description": "Internal processing error"},
        502: {"description": "OCR provider error or incomplete result"},
        503: {"description": "All document slots are busy"},
        504: {"description": "PDF download or OCR provider timeout"},
    },
)
async def ocr_endpoint(
    request: Request,
    pdf_service: PDFServiceDep,
    ocr_service: OCRServiceDep,
) -> OCRResponse:
    start = time.perf_counter()
    if pdf_service.documents.locked():
        raise HTTPException(503, "All document slots are busy. Try again later.")
    async with pdf_service.documents:
        data = await _read_input(request, pdf_service)
        async with pdf_service.document(data) as (path, count):
            text = await ocr_service.process_document(count, partial(pdf_service.render, path))
    return OCRResponse(
        text=text,
        status=OCRStatus.SUCCESS,
        pages_processed=count,
        processing_time_ms=int((time.perf_counter() - start) * 1000),
    )


def _bounded_request(request: Request, remaining: int) -> Request:
    # Enforce the bound before Starlette spools uploads, including chunked requests.
    async def receive() -> Message:
        nonlocal remaining
        message = await request.receive()
        remaining -= len(message.get("body", b""))
        if remaining < 0:
            raise LimitExceeded("Request body exceeds the byte limit")
        return message

    return Request(request.scope, receive)


async def _read_input(request: Request, pdf: PDFService) -> bytes:
    limit = pdf.settings.max_pdf_bytes
    media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    request = _bounded_request(
        request, FORM_OVERHEAD + (limit if media == "multipart/form-data" else 0)
    )
    if media == "application/json":
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid JSON") from None
        if not isinstance(body, dict) or "file" in body:
            raise ValidationError("JSON input must contain a PDF URL")
        url = body.get("url")
    else:
        async with request.form(max_files=1, max_fields=1, max_part_size=FORM_OVERHEAD) as form:
            url = form.get("url")
            file = form.get("file")
            if file is not None:
                if url is not None or not isinstance(file, UploadFile):
                    raise ValidationError("Provide one PDF upload or URL")
                if file.size is not None and file.size > limit:
                    raise LimitExceeded("PDF exceeds the byte limit")
                return await file.read(limit + 1)
    if not url:
        raise ValidationError("Provide one PDF upload or URL")
    try:
        parsed = OCRRequest.model_validate({"url": url})
    except SchemaError:
        raise HTTPException(422, "Invalid PDF URL") from None
    return await pdf.download_pdf(str(parsed.url))
