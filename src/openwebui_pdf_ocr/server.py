"""HTTP protocol and server wiring for the Open WebUI external loader."""

from __future__ import annotations

import hmac
import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from . import __version__
from .config import Settings
from .extractors import DocumentExtractor
from .models import ModelSelector
from .vision import VisionClient


class OcrHTTPServer(ThreadingHTTPServer):
    """HTTP server carrying settings and the document extractor."""

    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        settings: Settings,
        extractor: DocumentExtractor,
    ) -> None:
        self.settings = settings
        self.extractor = extractor
        super().__init__(server_address, OcrRequestHandler)


class OcrRequestHandler(BaseHTTPRequestHandler):
    server_version = f"PDF-OCR/{__version__}"

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write("[pdf-ocr] " + (fmt % args) + "\n")

    def _json(self, code: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        api_key = self.server.settings.api_key
        if not api_key:
            return False
        expected = ("Bearer " + api_key).encode("utf-8")
        provided = self.headers.get("Authorization", "").encode("utf-8")
        return hmac.compare_digest(provided, expected)

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0].rstrip("/") == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"detail": "Not found"})

    def do_PUT(self) -> None:
        if self.path.split("?", 1)[0].rstrip("/") != "/process":
            self._json(404, {"detail": "Not found"})
            return
        if not self._authorized():
            self._json(401, {"detail": "Unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            self._json(400, {"detail": "Missing request body"})
            return
        settings = self.server.settings
        if length > settings.max_bytes:
            self._json(
                413,
                {"detail": f"File too large ({length} bytes; limit {settings.max_bytes})"},
            )
            return
        data = self.rfile.read(length)
        filename = unquote(self.headers.get("X-File-Name") or self.headers.get("X-Filename") or "")
        content_type = self.headers.get("Content-Type", "")
        try:
            result = self.server.extractor.extract(data, content_type, filename)
        except ValueError as exc:
            sys.stderr.write(f"[pdf-ocr] {filename}: {exc}\n")
            self._json(415, {"detail": str(exc)})
        except Exception as exc:
            sys.stderr.write(
                f"[pdf-ocr] {filename}: extraction failed: {exc}\n"
                f"{traceback.format_exc()[-1200:]}\n"
            )
            self._json(502, {"detail": f"OCR extraction failed: {exc}"})
        else:
            self._json(200, result)


def create_server(
    settings: Settings,
    extractor: DocumentExtractor,
    *,
    host: str = "0.0.0.0",
    port: int | None = None,
) -> OcrHTTPServer:
    address = (host, settings.port if port is None else port)
    return OcrHTTPServer(address, settings, extractor)


def serve(settings: Settings) -> None:
    if not settings.api_key:
        sys.stderr.write("[pdf-ocr] PDF_OCR_API_KEY is required\n")
        raise SystemExit(1)
    if not settings.bifrost_api_key:
        sys.stderr.write("[pdf-ocr] warning: BIFROST_API_KEY is empty; image/OCR pages will fail\n")

    selector = ModelSelector(settings)
    extractor = DocumentExtractor(settings, VisionClient(settings, selector))
    server = create_server(settings, extractor)
    sys.stderr.write(
        f"[pdf-ocr] listening on :{settings.port}; version={__version__}; "
        f"model={settings.ocr_model} preference={','.join(settings.ocr_models)}; "
        f"max_pages={settings.max_pages}; dpi={settings.dpi}; "
        f"concurrency={settings.concurrency}; "
        f"effort={settings.ocr_reasoning_effort or 'default'}\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
