import base64
import contextlib
import io
import json
import unittest
import urllib.error
from unittest import mock

from openwebui_pdf_ocr import vision as vision_module
from openwebui_pdf_ocr.config import Settings
from openwebui_pdf_ocr.models import ModelSelector
from openwebui_pdf_ocr.vision import OCR_INSTRUCTION, VisionClient


class FakeResponse:
    def __init__(self, content):
        self.body = json.dumps(
            {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        ).encode("utf-8")

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def http_error(code):
    return urllib.error.HTTPError(
        "http://bifrost.test/v1/chat/completions",
        code,
        "request failed",
        {},
        io.BytesIO(b'{"error":"test failure"}'),
    )


def make_client(overrides=None):
    values = {
        "bifrost_api_key": "test-bifrost-key",
        "bifrost_url": "http://bifrost.test/v1",
    }
    values.update(overrides or {})
    settings = Settings(**values)
    selector = mock.Mock(spec=ModelSelector)
    selector.candidates.return_value = ["deepseek-v4.1-flash"]
    return settings, selector


def fail_once_then_ok(code):
    payloads = []

    def fake_urlopen(request, timeout=None):
        payloads.append(json.loads(request.data.decode("utf-8")))
        if len(payloads) == 1:
            raise http_error(code)
        return FakeResponse("OK")

    return payloads, fake_urlopen


class VisionTests(unittest.TestCase):
    def test_request_payload_and_list_content(self):
        settings, selector = make_client()
        client = VisionClient(settings, selector)
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            return FakeResponse(
                [{"type": "text", "text": "HELLO"}, {"type": "text", "text": " WORLD"}]
            )

        with mock.patch.object(vision_module.urllib.request, "urlopen", side_effect=fake_urlopen):
            text = client._request("deepseek-v4.1-flash", "QUJD", "image/png", "sess-1", True, 30)

        self.assertEqual(text, "HELLO WORLD")
        request = captured["request"]
        self.assertEqual(request.full_url, "http://bifrost.test/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-bifrost-key")
        self.assertEqual(request.get_header("X-bf-session-id"), "sess-1")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "deepseek-v4.1-flash")
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertEqual(payload["max_tokens"], settings.max_tokens)
        content = payload["messages"][0]["content"]
        self.assertEqual(content[0]["text"], OCR_INSTRUCTION)
        self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,QUJD")

    def test_effort_is_dropped_on_400_and_422_then_retried(self):
        for code in (400, 422):
            with self.subTest(code=code):
                _settings, selector = make_client()
                sleep = mock.Mock()
                client = VisionClient(_settings, selector, monotonic=lambda: 0.0, sleep=sleep)
                payloads, fake_urlopen = fail_once_then_ok(code)

                with mock.patch.object(
                    vision_module.urllib.request, "urlopen", side_effect=fake_urlopen
                ):
                    text = client._ocr_with_model(
                        "deepseek-v4.1-flash", "QUJD", "image/png", "sess", 10.0
                    )

                self.assertEqual(text, "OK")
                self.assertEqual(len(payloads), 2)
                self.assertIn("reasoning_effort", payloads[0])
                self.assertNotIn("reasoning_effort", payloads[1])
                sleep.assert_not_called()

    def test_transient_500_keeps_effort_on_retry(self):
        settings, selector = make_client()
        sleep = mock.Mock()
        client = VisionClient(settings, selector, monotonic=lambda: 0.0, sleep=sleep)
        payloads = []

        def fake_urlopen(request, timeout=None):
            payloads.append(json.loads(request.data.decode("utf-8")))
            if len(payloads) == 1:
                raise http_error(500)
            return FakeResponse("RECOVERED")

        with mock.patch.object(vision_module.urllib.request, "urlopen", side_effect=fake_urlopen):
            text = client._ocr_with_model("deepseek-v4.1-flash", "QUJD", "image/png", "sess", 10.0)

        self.assertEqual(text, "RECOVERED")
        self.assertEqual(len(payloads), 2)
        self.assertTrue(all(payload.get("reasoning_effort") == "low" for payload in payloads))
        sleep.assert_called_once_with(0.5)

    def test_socket_timeout_is_retried_as_transient_failure(self):
        settings, selector = make_client()
        sleep = mock.Mock()
        client = VisionClient(settings, selector, monotonic=lambda: 0.0, sleep=sleep)
        with mock.patch.object(
            vision_module.urllib.request,
            "urlopen",
            side_effect=[TimeoutError("timed out"), FakeResponse("RECOVERED")],
        ) as urlopen:
            text = client._ocr_with_model("deepseek-v4.1-flash", "QUJD", "image/png", "sess", 10.0)
        self.assertEqual(text, "RECOVERED")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(0.5)

    def test_non_retryable_4xx_fails_fast(self):
        settings, selector = make_client()
        sleep = mock.Mock()
        client = VisionClient(settings, selector, monotonic=lambda: 0.0, sleep=sleep)
        with mock.patch.object(
            vision_module.urllib.request, "urlopen", side_effect=http_error(401)
        ) as urlopen:
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                client._ocr_with_model("deepseek-v4.1-flash", "QUJD", "image/png", "sess", 10.0)
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_effort_retry_respects_attempt_limit(self):
        settings, selector = make_client(overrides={"model_attempts": 1})
        sleep = mock.Mock()
        client = VisionClient(settings, selector, monotonic=lambda: 0.0, sleep=sleep)
        with mock.patch.object(
            vision_module.urllib.request, "urlopen", side_effect=http_error(400)
        ) as urlopen:
            with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
                client._ocr_with_model("deepseek-v4.1-flash", "QUJD", "image/png", "sess", 10.0)
        self.assertEqual(urlopen.call_count, 1)

    def test_semaphore_wait_timeout_is_reported(self):
        settings, selector = make_client()
        client = VisionClient(settings, selector, monotonic=lambda: 0.0, sleep=mock.Mock())
        semaphore = mock.Mock()
        semaphore.acquire.return_value = False
        client._semaphore = semaphore
        with mock.patch.object(vision_module.urllib.request, "urlopen") as urlopen:
            with self.assertRaisesRegex(TimeoutError, "global concurrency wait timed out"):
                client._ocr_with_model("deepseek-v4.1-flash", "QUJD", "image/png", "sess", 2.0)
        semaphore.acquire.assert_called_once_with(timeout=2.0)
        semaphore.release.assert_not_called()
        urlopen.assert_not_called()

    def test_deadline_is_rechecked_after_semaphore_acquire(self):
        settings, selector = make_client()
        clock = {"now": 0.0}
        client = VisionClient(settings, selector, monotonic=lambda: clock["now"], sleep=mock.Mock())
        semaphore = mock.Mock()

        def acquire(timeout=None):
            clock["now"] = 5.0
            return True

        semaphore.acquire.side_effect = acquire
        client._semaphore = semaphore
        with mock.patch.object(vision_module.urllib.request, "urlopen") as urlopen:
            with self.assertRaisesRegex(TimeoutError, "budget exhausted"):
                client._ocr_with_model("deepseek-v4.1-flash", "QUJD", "image/png", "sess", 2.0)
        semaphore.acquire.assert_called_once_with(timeout=2.0)
        semaphore.release.assert_called_once_with()
        urlopen.assert_not_called()

    def test_ocr_tries_next_model_after_failure(self):
        settings, selector = make_client()
        selector.candidates.return_value = ["primary", "fallback"]
        client = VisionClient(settings, selector, monotonic=lambda: 0.0)
        with mock.patch.object(
            client,
            "_ocr_with_model",
            side_effect=[RuntimeError("primary down"), "OCR TEXT"],
        ) as ocr_with_model:
            with contextlib.redirect_stderr(io.StringIO()):
                text = client.ocr(b"image-bytes", "image/png", "sess")
        self.assertEqual(text, "OCR TEXT")
        self.assertEqual(ocr_with_model.call_count, 2)
        self.assertEqual(ocr_with_model.call_args_list[0].args[0], "primary")
        self.assertEqual(ocr_with_model.call_args_list[1].args[0], "fallback")
        encoded = base64.b64encode(b"image-bytes").decode("ascii")
        self.assertEqual(ocr_with_model.call_args_list[0].args[1], encoded)

    def test_page_budget_stops_fallback(self):
        settings, selector = make_client(overrides={"page_total_timeout": 5})
        selector.candidates.return_value = ["primary", "fallback"]
        client = VisionClient(settings, selector, monotonic=mock.Mock(side_effect=[0.0, 0.0, 10.0]))
        with mock.patch.object(
            client, "_ocr_with_model", side_effect=RuntimeError("down")
        ) as ocr_with_model:
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(TimeoutError, "budget exhausted"):
                    client.ocr(b"image-bytes", "image/png", "sess")
        self.assertEqual(ocr_with_model.call_count, 1)

    def test_missing_bifrost_key_fails_clearly(self):
        settings, selector = make_client(overrides={"bifrost_api_key": ""})
        client = VisionClient(settings, selector)
        with self.assertRaisesRegex(RuntimeError, "BIFROST_API_KEY is not configured"):
            client.ocr(b"image-bytes", "image/png", "sess")


if __name__ == "__main__":
    unittest.main()
