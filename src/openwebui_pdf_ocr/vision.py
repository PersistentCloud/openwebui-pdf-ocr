"""Vision model requests, retries, concurrency limits and fallbacks."""

from __future__ import annotations

import base64
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from .config import Settings
from .models import ModelSelector

OCR_INSTRUCTION = (
    "You are an OCR engine. Transcribe all readable text from this page image exactly, "
    "preserving the original language, reading order, headings, lists and tables. "
    "Return only the transcribed text in Markdown. Do not summarize, explain or add "
    "commentary. If there is no readable text, return an empty string."
)
RETRYABLE_HTTP_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


class VisionClient:
    """OCR images through Bifrost with retry, timeout and fallback handling."""

    def __init__(
        self,
        settings: Settings,
        selector: ModelSelector,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._selector = selector
        self._monotonic = monotonic
        self._sleep = sleep
        self._semaphore = threading.BoundedSemaphore(settings.global_concurrency)

    def ocr(self, image_bytes: bytes, mime: str, session_id: str) -> str:
        if not self._settings.bifrost_api_key:
            raise RuntimeError("BIFROST_API_KEY is not configured")
        encoded = base64.b64encode(image_bytes).decode("ascii")
        deadline = self._monotonic() + self._settings.page_total_timeout
        candidates = self._selector.candidates()
        last_error: Exception | None = None
        for index, model in enumerate(candidates):
            if self._monotonic() >= deadline:
                last_error = TimeoutError("OCR total page time budget exhausted")
                sys.stderr.write("[pdf-ocr] OCR page time budget exhausted before next model\n")
                break
            started = time.time()
            try:
                text = self._ocr_with_model(model, encoded, mime, session_id, deadline)
                sys.stderr.write(
                    f"[pdf-ocr] vision OCR {model} ok in {time.time() - started:.1f}s "
                    f"({len(text)} chars)\n"
                )
                return text
            except Exception as exc:
                last_error = exc
                suffix = ""
                if index + 1 < len(candidates):
                    suffix = f"; trying fallback {candidates[index + 1]}"
                sys.stderr.write(f"[pdf-ocr] vision OCR {model} failed: {exc}{suffix}\n")
        raise last_error or RuntimeError("vision OCR failed")

    def _ocr_with_model(
        self,
        model: str,
        encoded: str,
        mime: str,
        session_id: str,
        deadline: float,
    ) -> str:
        last_error: Exception | None = None
        effort_enabled = bool(self._settings.ocr_reasoning_effort)
        attempt = 0
        while attempt < self._settings.model_attempts:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise TimeoutError("OCR total page time budget exhausted")
            if not self._semaphore.acquire(timeout=max(0.1, remaining)):
                last_error = TimeoutError("OCR global concurrency wait timed out")
                break
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                self._semaphore.release()
                raise TimeoutError("OCR total page time budget exhausted")
            timeout = min(self._settings.page_timeout, max(0.1, remaining))
            attempt += 1
            try:
                return self._request(model, encoded, mime, session_id, effort_enabled, timeout)
            except urllib.error.HTTPError as exc:
                try:
                    detail = exc.read().decode("utf-8", "replace")[:400]
                except Exception:
                    detail = ""
                finally:
                    exc.close()
                last_error = RuntimeError(f"vision model HTTP {exc.code}: {detail}")
                if effort_enabled and exc.code in (400, 422):
                    effort_enabled = False
                    continue
                if exc.code not in RETRYABLE_HTTP_STATUS:
                    raise last_error from exc
            except Exception as exc:
                last_error = RuntimeError(f"vision model request failed: {exc}")
            finally:
                self._semaphore.release()
            if attempt < self._settings.model_attempts:
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    break
                self._sleep(min(0.5, max(0.0, remaining)))
        raise last_error or RuntimeError("vision model request failed")

    def _request(
        self,
        model: str,
        encoded: str,
        mime: str,
        session_id: str,
        include_effort: bool,
        timeout: float,
    ) -> str:
        payload: dict[str, object] = {
            "model": model,
            "max_tokens": self._settings.max_tokens,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": OCR_INSTRUCTION},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{encoded}"},
                        },
                    ],
                }
            ],
        }
        if include_effort and self._settings.ocr_reasoning_effort:
            payload["reasoning_effort"] = self._settings.ocr_reasoning_effort
        request = urllib.request.Request(
            self._settings.bifrost_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self._settings.bifrost_api_key,
                "x-bf-session-id": session_id,
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
        message = (data.get("choices") or [{}])[0].get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") if isinstance(part, dict) else str(part) for part in content
            )
        finish = (data.get("choices") or [{}])[0].get("finish_reason") or ""
        if finish == "length":
            sys.stderr.write(
                f"[pdf-ocr] warning: OCR output reached max_tokens ({self._settings.max_tokens})\n"
            )
        return str(content).strip()
