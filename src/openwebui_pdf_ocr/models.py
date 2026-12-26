"""Bifrost model discovery, caching and OCR candidate ordering."""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from collections.abc import Callable

from .config import DEFAULT_OCR_MODELS, Settings


class ModelSelector:
    """Discover models from Bifrost and order configured OCR candidates."""

    def __init__(self, settings: Settings, *, clock: Callable[[], float] = time.time) -> None:
        self._settings = settings
        self._clock = clock
        self._cache_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._models: set[str] | None = None
        self._fetched_at = 0.0

    def available_models(self) -> set[str]:
        now = self._clock()
        with self._cache_lock:
            if (
                self._models is not None
                and now - self._fetched_at < self._settings.ocr_model_cache_ttl
            ):
                return set(self._models)
            cached = self._models

        # If another request is refreshing, serve stale cache immediately.
        if not self._refresh_lock.acquire(blocking=False):
            if cached is not None:
                return set(cached)
            with self._refresh_lock:
                with self._cache_lock:
                    return set(self._models or ())

        try:
            now = self._clock()
            with self._cache_lock:
                if (
                    self._models is not None
                    and now - self._fetched_at < self._settings.ocr_model_cache_ttl
                ):
                    return set(self._models)
            models = self._fetch_models()
            with self._cache_lock:
                if models is not None:
                    self._models = models
                    self._fetched_at = self._clock()
                    return set(models)
                self._fetched_at = self._clock()
                if self._models is not None:
                    return set(self._models)
                self._models = set()
                return set()
        finally:
            self._refresh_lock.release()

    def _fetch_models(self) -> set[str] | None:
        if not self._settings.bifrost_api_key:
            return None
        try:
            request = urllib.request.Request(
                self._settings.bifrost_url + "/models",
                headers={"Authorization": "Bearer " + self._settings.bifrost_api_key},
                method="GET",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise ValueError("unexpected /models response shape")
            names: set[str] = set()
            for item in payload["data"]:
                if not isinstance(item, dict):
                    continue
                model_id = str(item.get("id") or "").strip()
                if not model_id:
                    continue
                names.add(model_id)
                if "/" in model_id:
                    names.add(model_id.split("/", 1)[1])
        except Exception as exc:
            sys.stderr.write(f"[pdf-ocr] could not list Bifrost models: {exc}\n")
            return None
        return names

    def candidates(self) -> list[str]:
        explicit = (
            self._settings.ocr_model
            if self._settings.ocr_model and self._settings.ocr_model.lower() != "auto"
            else ""
        )
        configured: list[str] = []
        if explicit:
            configured.append(explicit)
        for model in self._settings.ocr_models:
            if model not in configured:
                configured.append(model)
        if not configured:
            configured = [DEFAULT_OCR_MODELS[0]]
        available = self.available_models()
        if not available:
            return configured
        discovered = [model for model in configured if model in available]
        rest = [model for model in configured if model not in available]
        if explicit and explicit not in discovered:
            return [explicit] + discovered + [model for model in rest if model != explicit]
        if discovered:
            return discovered + rest
        return configured
