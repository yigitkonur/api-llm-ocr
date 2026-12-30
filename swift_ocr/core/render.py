"""Picklable worker functions. Only child processes open documents with PyMuPDF."""

import base64

import pymupdf

from swift_ocr.core.exceptions import ApiLlmOcrError, LimitExceeded, ValidationError
from swift_ocr.schemas import PageImage


def inspect_pdf(path: str, zoom: int, max_pages: int, max_pixels: int) -> int:
    """Check every page before the first billable request."""
    try:
        with pymupdf.open(path, filetype="pdf") as document:
            if document.needs_pass or not document.is_pdf or document.page_count < 1:
                raise ValidationError("Expected a non-empty, unencrypted PDF")
            if document.page_count > max_pages:
                raise LimitExceeded("PDF exceeds the page limit")
            matrix = pymupdf.Matrix(zoom, zoom)
            for page in document:
                rect = (page.rect * matrix).irect
                if rect.is_empty or rect.is_infinite:
                    raise ValidationError("Invalid PDF page dimensions")
                if rect.width * rect.height > max_pixels:
                    raise LimitExceeded("PDF page exceeds the pixel limit")
            return int(document.page_count)
    except ApiLlmOcrError:
        raise
    except (ValueError, RuntimeError, pymupdf.FileDataError):
        raise ValidationError("Invalid or unreadable PDF") from None


def render_pages(path: str, pages: range, zoom: int) -> list[PageImage]:
    images = []
    with pymupdf.open(path, filetype="pdf") as document:
        matrix = pymupdf.Matrix(zoom, zoom)
        for index in pages:
            pixmap = document[index].get_pixmap(matrix=matrix, alpha=False)
            encoded = base64.b64encode(pixmap.tobytes("png")).decode("ascii")
            images.append(
                PageImage(page_number=index + 1, data_url="data:image/png;base64," + encoded)
            )
    return images
