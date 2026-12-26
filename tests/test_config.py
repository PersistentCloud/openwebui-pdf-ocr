import importlib.metadata
import unittest

import openwebui_pdf_ocr
from openwebui_pdf_ocr.config import DEFAULT_MAX_BYTES, Settings


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        settings = Settings.from_env({})
        self.assertEqual(settings, Settings())
        self.assertEqual(settings.port, 8080)
        self.assertEqual(settings.bifrost_url, "http://bifrost:8080/v1")
        self.assertEqual(settings.ocr_model, "auto")
        self.assertEqual(settings.ocr_models, ("deepseek-v4.1-flash", "kimi-k3.2-flash"))
        self.assertEqual(settings.ocr_reasoning_effort, "low")
        self.assertEqual(settings.concurrency, 2)
        self.assertEqual(settings.global_concurrency, 4)
        self.assertEqual(settings.max_bytes, DEFAULT_MAX_BYTES)

    def test_parses_environment_values(self):
        settings = Settings.from_env(
            {
                "PDF_OCR_PORT": "9000",
                "PDF_OCR_API_KEY": "loader-key",
                "BIFROST_BASE_URL": "http://bifrost.test/v1/",
                "BIFROST_API_KEY": "bifrost-key",
                "OCR_MODEL": " auto ",
                "OCR_MODELS": " model-a, , model-b ",
                "OCR_REASONING_EFFORT": " medium ",
                "OCR_MODEL_CACHE_TTL": "60",
                "PDF_OCR_MAX_PAGES": "12",
                "PDF_OCR_CONCURRENCY": "5",
                "PDF_OCR_DPI": "120",
                "PDF_OCR_MAX_TOKENS": "4096",
                "PDF_OCR_PAGE_TIMEOUT": "45.5",
                "PDF_OCR_TOTAL_PAGE_TIMEOUT": "90.5",
                "PDF_OCR_MODEL_ATTEMPTS": "3",
                "PDF_OCR_GLOBAL_CONCURRENCY": "2",
                "PDF_OCR_MIN_TEXT_CHARS": "10",
                "PDF_OCR_MAX_BYTES": "12345",
            }
        )
        self.assertEqual(settings.port, 9000)
        self.assertEqual(settings.api_key, "loader-key")
        self.assertEqual(settings.bifrost_url, "http://bifrost.test/v1")
        self.assertEqual(settings.bifrost_api_key, "bifrost-key")
        self.assertEqual(settings.ocr_model, "auto")
        self.assertEqual(settings.ocr_models, ("model-a", "model-b"))
        self.assertEqual(settings.ocr_reasoning_effort, "medium")
        self.assertEqual(settings.ocr_model_cache_ttl, 60)
        self.assertEqual(settings.max_pages, 12)
        self.assertEqual(settings.concurrency, 5)
        self.assertEqual(settings.dpi, 120)
        self.assertEqual(settings.max_tokens, 4096)
        self.assertEqual(settings.page_timeout, 45.5)
        self.assertEqual(settings.page_total_timeout, 90.5)
        self.assertEqual(settings.model_attempts, 3)
        self.assertEqual(settings.global_concurrency, 2)
        self.assertEqual(settings.min_text_chars, 10)
        self.assertEqual(settings.max_bytes, 12345)

    def test_clamps_minimums_and_allows_empty_model_list(self):
        settings = Settings.from_env(
            {
                "PDF_OCR_CONCURRENCY": "0",
                "PDF_OCR_GLOBAL_CONCURRENCY": "-2",
                "PDF_OCR_MODEL_ATTEMPTS": "0",
                "OCR_MODELS": " , ",
                "OCR_MODEL": " auto ",
            }
        )
        self.assertEqual(settings.concurrency, 1)
        self.assertEqual(settings.global_concurrency, 1)
        self.assertEqual(settings.model_attempts, 1)
        self.assertEqual(settings.ocr_models, ())
        self.assertEqual(settings.ocr_model, "auto")

    def test_package_version_comes_from_installed_metadata(self):
        self.assertEqual(
            openwebui_pdf_ocr.__version__,
            importlib.metadata.version("openwebui-pdf-ocr"),
        )
        self.assertRegex(openwebui_pdf_ocr.__version__, r"^\d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
