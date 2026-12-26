"""Document routing and PDF/image extraction with optional vision OCR."""

from __future__ import annotations

import io
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pypdfium2 as pdfium
from pypdf import PdfReader

from .config import Settings
from .office import decode_text, extract_office_text, strip_html
from .vision import VisionClient

PDF_LOCK = threading.Lock()

IMAGE_EXT_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
}
IMAGE_MIMES = frozenset(IMAGE_EXT_MIME.values())

TEXT_EXTS = {
    "txt",
    "md",
    "markdown",
    "csv",
    "tsv",
    "json",
    "jsonl",
    "xml",
    "yaml",
    "yml",
    "log",
    "py",
    "js",
    "mjs",
    "cjs",
    "ts",
    "tsx",
    "jsx",
    "css",
    "scss",
    "sh",
    "bash",
    "sql",
    "rst",
    "ini",
    "conf",
    "cfg",
    "toml",
    "tex",
    "env",
    "properties",
    "srt",
    "vtt",
}
HTML_EXTS = {"html", "htm", "xhtml"}
OFFICE_EXTS = {"docx", "xlsx", "pptx", "odt", "epub"}
OFFICE_MIME_EXT = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/epub+zip": "epub",
}


def _render_page_png(document: pdfium.PdfDocument, index: int, dpi: int) -> bytes:
    page = None
    bitmap = None
    image = None
    try:
        page = document[index]
        bitmap = page.render(scale=dpi / 72)
        image = bitmap.to_pil()
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()
    finally:
        if image is not None:
            image.close()
            image = None
        if bitmap is not None:
            bitmap.close()
            bitmap = None
        if page is not None:
            page.close()
            page = None


def _rasterize_pdf(
    data: bytes, max_pages: int, dpi: int, min_text_chars: int
) -> tuple[int, list[tuple[int, str, bytes | None]]]:
    """Extract PDF text and rasterize scanned pages; callers hold PDF_LOCK."""
    reader = None
    document = None
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            decrypted = reader.decrypt("")
            if not decrypted:
                raise ValueError("encrypted PDF requires a password")
        total = len(reader.pages)
        limit = min(total, max_pages)
        page_texts: list[tuple[int, str]] = []
        for index in range(limit):
            text = (reader.pages[index].extract_text() or "").strip()
            page_texts.append((index, text))

        scan_indices = [index for index, text in page_texts if len(text) < min_text_chars]
        rendered: dict[int, bytes] = {}
        if scan_indices:
            document = pdfium.PdfDocument(data)
            if len(document) < limit:
                raise ValueError("PDF page count mismatch while rendering")
            for index in scan_indices:
                rendered[index] = _render_page_png(document, index, dpi)

        pages = [(index, text, rendered.get(index)) for index, text in page_texts]
    finally:
        if document is not None:
            document.close()
            document = None
        reader = None
    return total, pages


class DocumentExtractor:
    """Extract text from uploads, calling vision OCR for scanned pages and images."""

    def __init__(self, settings: Settings, vision: VisionClient) -> None:
        self._settings = settings
        self._vision = vision

    def extract(
        self, data: bytes, content_type: str, filename: str
    ) -> dict[str, object] | list[dict[str, object]]:
        mime = (content_type or "").split(";", 1)[0].strip().lower()
        ext = os.path.splitext(filename or "")[1].lower().lstrip(".")
        started = time.time()

        if mime == "application/pdf" or ext == "pdf":
            result: dict[str, object] | list[dict[str, object]] = self._extract_pdf(data, filename)
        elif mime.startswith("image/") or ext in IMAGE_EXT_MIME:
            mime = IMAGE_EXT_MIME.get(ext, mime or "image/png")
            if mime not in IMAGE_MIMES:
                raise ValueError(f"Unsupported image type: {mime or ext or 'unknown'}")
            result = self._extract_image(data, mime, filename)
        elif ext in OFFICE_EXTS or mime in OFFICE_MIME_EXT:
            if ext not in OFFICE_EXTS:
                ext = OFFICE_MIME_EXT.get(mime, "")
            text = extract_office_text(data, ext)
            result = {"page_content": text, "metadata": {}}
        elif (
            mime.startswith("text/")
            or mime in ("application/json", "application/xml", "application/x-yaml")
            or ext in TEXT_EXTS
            or ext in HTML_EXTS
        ):
            text = decode_text(data)
            if ext in HTML_EXTS or mime in ("text/html", "application/xhtml+xml"):
                text = strip_html(text)
            result = {"page_content": text, "metadata": {}}
        else:
            try:
                decoded = decode_text(data)
                if "\x00" in decoded[:2048]:
                    raise ValueError(f"Unsupported binary file type ({mime or ext or 'unknown'})")
                result = {"page_content": decoded, "metadata": {}}
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(
                    f"Unsupported file type ({mime or ext or 'unknown'}): {exc}"
                ) from exc

        sys.stderr.write(
            f"[pdf-ocr] extracted {filename or 'file'} in {time.time() - started:.1f}s\n"
        )
        return result

    def _extract_pdf(self, data: bytes, filename: str) -> list[dict[str, object]]:
        try:
            with PDF_LOCK:
                total, pages = _rasterize_pdf(
                    data,
                    self._settings.max_pages,
                    self._settings.dpi,
                    self._settings.min_text_chars,
                )
        except Exception as exc:
            raise ValueError(f"Invalid or corrupt PDF: {exc}") from exc
        limit = min(total, self._settings.max_pages)

        session_id = "pdf-ocr-" + uuid.uuid4().hex

        results: dict[int, str] = {}
        ocr_pages = [(idx, png) for idx, _text, png in pages if png is not None]
        if ocr_pages:

            def run_one(item: tuple[int, bytes]) -> tuple[int, str]:
                index, png = item
                return index, self._vision.ocr(png, "image/png", session_id)

            with ThreadPoolExecutor(max_workers=self._settings.concurrency) as pool:
                futures = [pool.submit(run_one, item) for item in ocr_pages]
                for future in futures:
                    index, text = future.result()
                    results[index] = text

        output: list[dict[str, object]] = []
        for index, extracted, png in pages:
            if png is None:
                content = extracted
            else:
                try:
                    content = results[index]
                    if not content and extracted:
                        content = extracted
                except Exception:
                    if extracted:
                        content = extracted
                    else:
                        raise
            output.append({"page_content": content, "metadata": {"page": index}})

        if total > limit:
            output.append(
                {
                    "page_content": f"[PDF OCR truncated after {limit} of {total} pages]",
                    "metadata": {"page": limit},
                }
            )
        sys.stderr.write(
            f"[pdf-ocr] {filename or 'document.pdf'}: {total} page(s), "
            f"{len(pages) - len(ocr_pages)} text page(s), {len(ocr_pages)} OCR page(s)\n"
        )
        return output

    def _extract_image(self, data: bytes, mime: str, filename: str) -> dict[str, object]:
        session_id = "img-ocr-" + uuid.uuid4().hex
        text = self._vision.ocr(data, mime, session_id)
        sys.stderr.write(f"[pdf-ocr] image {filename or mime}: {len(text)} chars\n")
        return {"page_content": text, "metadata": {"page": 0}}
