"""Environment-based configuration for the OCR service."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_BIFROST_URL = "http://bifrost:8080/v1"
DEFAULT_OCR_MODELS = ("deepseek-v4.1-flash", "kimi-k3.2-flash")
DEFAULT_MAX_BYTES = 100 * 1024 * 1024


def _read_int(
    env: Mapping[str, str], name: str, default: int, *, minimum: int | None = None
) -> int:
    value = int(env.get(name, str(default)))
    return max(minimum, value) if minimum is not None else value


def _read_float(env: Mapping[str, str], name: str, default: float) -> float:
    return float(env.get(name, str(default)))


def _read_models(env: Mapping[str, str]) -> tuple[str, ...]:
    raw = env.get("OCR_MODELS", ",".join(DEFAULT_OCR_MODELS))
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True, slots=True)
class Settings:
    """Service settings, normally loaded once from environment variables."""

    port: int = 8080
    api_key: str = ""
    bifrost_url: str = DEFAULT_BIFROST_URL
    bifrost_api_key: str = ""
    ocr_model: str = "auto"
    ocr_models: tuple[str, ...] = DEFAULT_OCR_MODELS
    ocr_reasoning_effort: str = "low"
    ocr_model_cache_ttl: int = 300
    max_pages: int = 30
    concurrency: int = 2
    dpi: int = 150
    max_tokens: int = 8192
    page_timeout: float = 120.0
    page_total_timeout: float = 180.0
    model_attempts: int = 2
    global_concurrency: int = 4
    min_text_chars: int = 30
    max_bytes: int = DEFAULT_MAX_BYTES

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        source = os.environ if env is None else env
        return cls(
            port=int(source.get("PDF_OCR_PORT", "8080")),
            api_key=source.get("PDF_OCR_API_KEY", ""),
            bifrost_url=source.get("BIFROST_BASE_URL", DEFAULT_BIFROST_URL).rstrip("/"),
            bifrost_api_key=source.get("BIFROST_API_KEY", ""),
            ocr_model=source.get("OCR_MODEL", "auto").strip(),
            ocr_models=_read_models(source),
            ocr_reasoning_effort=source.get("OCR_REASONING_EFFORT", "low").strip(),
            ocr_model_cache_ttl=_read_int(source, "OCR_MODEL_CACHE_TTL", 300),
            max_pages=_read_int(source, "PDF_OCR_MAX_PAGES", 30),
            concurrency=_read_int(source, "PDF_OCR_CONCURRENCY", 2, minimum=1),
            dpi=_read_int(source, "PDF_OCR_DPI", 150),
            max_tokens=_read_int(source, "PDF_OCR_MAX_TOKENS", 8192),
            page_timeout=_read_float(source, "PDF_OCR_PAGE_TIMEOUT", 120.0),
            page_total_timeout=_read_float(source, "PDF_OCR_TOTAL_PAGE_TIMEOUT", 180.0),
            model_attempts=_read_int(source, "PDF_OCR_MODEL_ATTEMPTS", 2, minimum=1),
            global_concurrency=_read_int(source, "PDF_OCR_GLOBAL_CONCURRENCY", 4, minimum=1),
            min_text_chars=_read_int(source, "PDF_OCR_MIN_TEXT_CHARS", 30),
            max_bytes=_read_int(source, "PDF_OCR_MAX_BYTES", DEFAULT_MAX_BYTES),
        )
