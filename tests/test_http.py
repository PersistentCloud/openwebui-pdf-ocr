import dataclasses
import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from openwebui_pdf_ocr.config import Settings
from openwebui_pdf_ocr.extractors import DocumentExtractor
from openwebui_pdf_ocr.models import ModelSelector
from openwebui_pdf_ocr.server import create_server
from openwebui_pdf_ocr.vision import VisionClient
from tests.pdf_factory import make_pdf


class FakeBifrostHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            self.server.gets += 1
            if self.server.models_status != 200:
                self._send(self.server.models_status, {"error": "models unavailable"})
            else:
                self._send(200, {"data": self.server.models})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length)
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = None
        self.server.requests.append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "payload": payload,
            }
        )
        if self.server.fail_status:
            self._send(self.server.fail_status, {"error": "upstream failed"})
        else:
            self._send(
                200,
                {
                    "choices": [
                        {
                            "message": {"content": self.server.response_text},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )


class HttpServerTests(unittest.TestCase):
    def setUp(self):
        self.bifrost = ThreadingHTTPServer(("127.0.0.1", 0), FakeBifrostHandler)
        self.bifrost.daemon_threads = True
        self.bifrost.models = [
            {"id": "opencode-go/deepseek-v4.1-flash"},
            {"id": "kimi-k3.2-flash"},
        ]
        self.bifrost.models_status = 200
        self.bifrost.requests = []
        self.bifrost.gets = 0
        self.bifrost.fail_status = None
        self.bifrost.response_text = "SCANNED OCR TEXT"
        self.bifrost_thread = threading.Thread(target=self.bifrost.serve_forever, daemon=True)
        self.bifrost_thread.start()

        settings = Settings(
            api_key="loader-secret",
            bifrost_url=f"http://127.0.0.1:{self.bifrost.server_address[1]}/v1",
            bifrost_api_key="bifrost-secret",
            ocr_model="auto",
            ocr_models=("deepseek-v4.1-flash", "kimi-k3.2-flash"),
            ocr_reasoning_effort="low",
            ocr_model_cache_ttl=300,
            model_attempts=2,
            page_timeout=30,
            page_total_timeout=30,
            max_bytes=1024 * 1024,
        )
        self.sleep = mock.Mock()
        vision = VisionClient(settings, ModelSelector(settings), sleep=self.sleep)
        extractor = DocumentExtractor(settings, vision)
        self.ocr = create_server(settings, extractor, host="127.0.0.1", port=0)
        self.ocr_thread = threading.Thread(target=self.ocr.serve_forever, daemon=True)
        self.ocr_thread.start()

    def tearDown(self):
        for httpd, thread in ((self.ocr, self.ocr_thread), (self.bifrost, self.bifrost_thread)):
            httpd.shutdown()
            httpd.server_close()
            thread.join(2)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.ocr.server_address[1], timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            raw = response.read()
            content_type = response.getheader("Content-Type")
            status = response.status
        finally:
            conn.close()
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            data = raw
        return status, data, content_type

    def auth_headers(self, content_type, filename, *, legacy_name=False):
        return {
            "Authorization": "Bearer loader-secret",
            "Content-Type": content_type,
            "X-File-Name" if legacy_name else "X-Filename": filename,
        }

    def test_scanned_pdf_end_to_end_discovers_model_and_ocrs(self):
        pdf = make_pdf([None])

        status, data, content_type = self.request(
            "PUT",
            "/process",
            body=pdf,
            headers=self.auth_headers("application/pdf", "scan%20file.pdf"),
        )

        self.assertEqual(status, 200)
        self.assertEqual(content_type, "application/json; charset=utf-8")
        self.assertEqual(
            data,
            [{"page_content": "SCANNED OCR TEXT", "metadata": {"page": 0}}],
        )
        self.assertEqual(self.bifrost.gets, 1)
        self.assertEqual(len(self.bifrost.requests), 1)
        request = self.bifrost.requests[0]
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(request["headers"]["authorization"], "Bearer bifrost-secret")
        self.assertTrue(request["headers"]["x-bf-session-id"].startswith("pdf-ocr-"))
        payload = request["payload"]
        self.assertEqual(payload["model"], "deepseek-v4.1-flash")
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertEqual(payload["max_tokens"], 8192)
        self.assertIn(
            "data:image/png;base64,",
            payload["messages"][0]["content"][1]["image_url"]["url"],
        )

    def test_text_file_accepts_current_and_legacy_filename_headers(self):
        for legacy_name in (False, True):
            with self.subTest(legacy_name=legacy_name):
                status, data, _ = self.request(
                    "PUT",
                    "/process",
                    body=b"hello HTTP text",
                    headers=self.auth_headers("text/plain", "notes.txt", legacy_name=legacy_name),
                )
                self.assertEqual(status, 200)
                self.assertEqual(data, {"page_content": "hello HTTP text", "metadata": {}})
        self.assertEqual(self.bifrost.requests, [])

    def test_health_auth_methods_and_validation_errors(self):
        status, data, _ = self.request("GET", "/health")
        self.assertEqual((status, data), (200, {"status": "ok"}))
        status, _, _ = self.request("GET", "/missing")
        self.assertEqual(status, 404)
        status, _, _ = self.request(
            "PUT", "/missing", body=b"x", headers=self.auth_headers("text/plain", "a.txt")
        )
        self.assertEqual(status, 404)

        status, _, _ = self.request(
            "PUT", "/process", body=b"x", headers={"Content-Type": "text/plain"}
        )
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "PUT",
            "/process",
            body=b"x",
            headers={"Authorization": "Bearer wrong", "Content-Type": "text/plain"},
        )
        self.assertEqual(status, 401)

        status, _, _ = self.request(
            "PUT",
            "/process",
            body=b"",
            headers=self.auth_headers("text/plain", "empty.txt"),
        )
        self.assertEqual(status, 400)

        original_settings = self.ocr.settings
        self.ocr.settings = dataclasses.replace(original_settings, max_bytes=4)
        try:
            status, data, _ = self.request(
                "PUT",
                "/process",
                body=b"12345",
                headers=self.auth_headers("text/plain", "big.txt"),
            )
        finally:
            self.ocr.settings = original_settings
        self.assertEqual(status, 413)
        self.assertIn("File too large", data["detail"])

        status, data, _ = self.request(
            "PUT",
            "/process",
            body=b"\x00\x01binary",
            headers=self.auth_headers("application/octet-stream", "blob.bin"),
        )
        self.assertEqual(status, 415)
        self.assertIn("Unsupported binary file type", data["detail"])

        status, data, _ = self.request(
            "PUT",
            "/process",
            body=b"not a pdf",
            headers=self.auth_headers("application/pdf", "broken.pdf"),
        )
        self.assertEqual(status, 415)
        self.assertIn("Invalid or corrupt PDF", data["detail"])

    def test_upstream_failures_retry_and_try_fallback_then_return_502(self):
        self.bifrost.fail_status = 500
        status, data, _ = self.request(
            "PUT",
            "/process",
            body=b"image-bytes",
            headers=self.auth_headers("image/png", "scan.png"),
        )
        self.assertEqual(status, 502)
        self.assertIn("OCR extraction failed", data["detail"])
        self.assertEqual(
            [request["payload"]["model"] for request in self.bifrost.requests],
            [
                "deepseek-v4.1-flash",
                "deepseek-v4.1-flash",
                "kimi-k3.2-flash",
                "kimi-k3.2-flash",
            ],
        )
        self.assertEqual(self.sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
