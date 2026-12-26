import io
import json
import threading
import unittest
from unittest import mock

from openwebui_pdf_ocr import models as models_module
from openwebui_pdf_ocr.config import Settings
from openwebui_pdf_ocr.models import ModelSelector


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def make_selector(**overrides):
    settings = Settings(
        bifrost_api_key="test-bifrost-key",
        bifrost_url="http://bifrost.test/v1",
        **overrides,
    )
    return settings, ModelSelector(settings)


class ModelSelectionTests(unittest.TestCase):
    def test_discovers_prefixed_models_and_caches_result(self):
        _settings, selector = make_selector()

        def fake_urlopen(request, timeout=None):
            self.assertEqual(request.full_url, "http://bifrost.test/v1/models")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-bifrost-key")
            return FakeResponse(
                {
                    "data": [
                        {"id": "opencode-go/deepseek-v4.1-flash"},
                        {"id": "kimi-k3.2-flash"},
                    ]
                }
            )

        with mock.patch.object(
            models_module.urllib.request, "urlopen", side_effect=fake_urlopen
        ) as urlopen:
            self.assertEqual(
                selector.available_models(),
                {
                    "opencode-go/deepseek-v4.1-flash",
                    "deepseek-v4.1-flash",
                    "kimi-k3.2-flash",
                },
            )
            self.assertEqual(selector.candidates(), ["deepseek-v4.1-flash", "kimi-k3.2-flash"])
            self.assertEqual(urlopen.call_count, 1)

    def test_configured_fallbacks_are_retained_when_discovery_is_incomplete(self):
        _settings, selector = make_selector()
        cases = [
            (set(), ["deepseek-v4.1-flash", "kimi-k3.2-flash"]),
            ({"deepseek-v4.1-flash"}, ["deepseek-v4.1-flash", "kimi-k3.2-flash"]),
            ({"kimi-k3.2-flash"}, ["kimi-k3.2-flash", "deepseek-v4.1-flash"]),
        ]
        for available, expected in cases:
            with self.subTest(available=available):
                with mock.patch.object(selector, "available_models", return_value=available):
                    self.assertEqual(selector.candidates(), expected)

    def test_explicit_model_overrides_auto_but_keeps_fallbacks(self):
        _settings, selector = make_selector(ocr_model="not-a-real-model")
        with mock.patch.object(selector, "available_models", return_value={"deepseek-v4.1-flash"}):
            self.assertEqual(
                selector.candidates(),
                ["not-a-real-model", "deepseek-v4.1-flash", "kimi-k3.2-flash"],
            )

    def test_failed_refresh_preserves_last_good_cache(self):
        now = [0.0]
        settings = Settings(
            bifrost_api_key="test-bifrost-key",
            bifrost_url="http://bifrost.test/v1",
            ocr_model_cache_ttl=300,
        )
        selector = ModelSelector(settings, clock=lambda: now[0])
        good = FakeResponse({"data": [{"id": "opencode-go/deepseek-v4.1-flash"}]})
        with mock.patch.object(models_module.urllib.request, "urlopen", return_value=good):
            first = selector.available_models()
        self.assertIn("deepseek-v4.1-flash", first)
        now[0] = 301.0
        stderr = io.StringIO()
        with (
            mock.patch.object(models_module.urllib.request, "urlopen", side_effect=OSError("down")),
            mock.patch.object(models_module.sys, "stderr", stderr),
        ):
            self.assertEqual(selector.available_models(), first)
        self.assertIn("could not list Bifrost models", stderr.getvalue())

    def test_concurrent_cache_refresh_only_calls_bifrost_once(self):
        settings = Settings(
            bifrost_api_key="test-bifrost-key",
            bifrost_url="http://bifrost.test/v1",
            ocr_model_cache_ttl=300,
        )
        clock_lock = threading.Lock()
        clock_calls = 0
        waiter_started = threading.Event()

        def clock():
            nonlocal clock_calls
            with clock_lock:
                clock_calls += 1
                call = clock_calls
            if call >= 3:
                waiter_started.set()
            return 0.0

        selector = ModelSelector(settings, clock=clock)
        started = threading.Event()
        release = threading.Event()
        calls = 0

        def slow_urlopen(request, timeout=None):
            nonlocal calls
            calls += 1
            started.set()
            release.wait(5)
            return FakeResponse({"data": [{"id": "deepseek-v4.1-flash"}]})

        results = []

        def worker():
            results.append(selector.available_models())

        with mock.patch.object(models_module.urllib.request, "urlopen", side_effect=slow_urlopen):
            threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
            threads[0].start()
            self.assertTrue(started.wait(5))
            threads[1].start()
            self.assertTrue(waiter_started.wait(5))
            release.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual(calls, 1)
        self.assertEqual(results, [{"deepseek-v4.1-flash"}, {"deepseek-v4.1-flash"}])

    def test_malformed_models_response_uses_configured_fallbacks(self):
        payloads = [
            [],
            None,
            {"data": ["deepseek-v4.1-flash"]},
            {"data": "not-a-list"},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                _settings, selector = make_selector()
                stderr = io.StringIO()
                with (
                    mock.patch.object(
                        models_module.urllib.request,
                        "urlopen",
                        return_value=FakeResponse(payload),
                    ),
                    mock.patch.object(models_module.sys, "stderr", stderr),
                ):
                    self.assertEqual(selector.available_models(), set())
                    self.assertEqual(
                        selector.candidates(),
                        ["deepseek-v4.1-flash", "kimi-k3.2-flash"],
                    )

    def test_stale_cache_is_served_while_refresh_runs(self):
        now = [0.0]
        settings = Settings(
            bifrost_api_key="test-bifrost-key",
            bifrost_url="http://bifrost.test/v1",
            ocr_model_cache_ttl=300,
        )
        selector = ModelSelector(settings, clock=lambda: now[0])
        initial = {"opencode-go/deepseek-v4.1-flash", "deepseek-v4.1-flash"}
        with mock.patch.object(
            models_module.urllib.request,
            "urlopen",
            return_value=FakeResponse({"data": [{"id": "opencode-go/deepseek-v4.1-flash"}]}),
        ):
            self.assertEqual(selector.available_models(), initial)

        now[0] = 301.0
        started = threading.Event()
        release = threading.Event()

        def slow_urlopen(request, timeout=None):
            started.set()
            release.wait(5)
            return FakeResponse({"data": [{"id": "kimi-k3.2-flash"}]})

        refresh_results = []
        stale_results = []
        with mock.patch.object(models_module.urllib.request, "urlopen", side_effect=slow_urlopen):
            refresher = threading.Thread(
                target=lambda: refresh_results.append(selector.available_models())
            )
            refresher.start()
            try:
                self.assertTrue(started.wait(5))
                getter = threading.Thread(
                    target=lambda: stale_results.append(selector.available_models())
                )
                getter.start()
                getter.join(1.0)
                self.assertFalse(getter.is_alive(), "stale cache lookup blocked on refresh")
                self.assertEqual(stale_results, [initial])
            finally:
                release.set()
                refresher.join(5)
                if "getter" in locals():
                    getter.join(5)
        self.assertEqual(refresh_results, [{"kimi-k3.2-flash"}])
        self.assertEqual(selector.available_models(), {"kimi-k3.2-flash"})


if __name__ == "__main__":
    unittest.main()
