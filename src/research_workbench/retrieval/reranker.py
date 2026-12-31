"""Local reranker providers: ONNX FastEmbed Cross-Encoder with lexical coverage fallback."""

from __future__ import annotations

import contextlib
import importlib.util
import re
import sys
import threading
from pathlib import Path
from typing import Any

from research_workbench.domain import ComponentHealth, RerankerProvider

_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)
_ENGLISH_ONLY_MODEL_MARKERS = ("ms-marco", "-tiny-en", "-turbo-en")


def _is_english_only_model(model_name: str) -> bool:
    lower = model_name.lower()
    return any(marker in lower for marker in _ENGLISH_ONLY_MODEL_MARKERS)


def _has_non_latin_letters(text: str) -> bool:
    return any(ch.isalpha() and ord(ch) > 0x024F for ch in text)


class NoOpReranker:
    @property
    def backend_name(self) -> str:
        return "none"

    @property
    def model_name(self) -> str:
        return "none"

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        return [0.0 for _ in texts]


class LexicalOverlapReranker:
    """Deterministic zero-download reranker scoring token coverage, bigram overlap, and phrase hits."""

    @property
    def backend_name(self) -> str:
        return "lexical"

    @property
    def model_name(self) -> str:
        return "lexical-overlap-v1"

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        q_norm = " ".join(_TOKEN_RE.findall(query.lower()))
        q_tokens = _TOKEN_RE.findall(query.lower())
        if not q_tokens:
            return [0.0 for _ in texts]
        q_set = set(q_tokens)
        q_bigrams = set(zip(q_tokens, q_tokens[1:], strict=False))

        scores: list[float] = []
        for text in texts:
            t_tokens = _TOKEN_RE.findall(text.lower())
            if not t_tokens:
                scores.append(0.0)
                continue
            t_set = set(t_tokens)
            t_bigrams = set(zip(t_tokens, t_tokens[1:], strict=False))
            coverage = len(q_set & t_set) / len(q_set)
            bigram_cov = (len(q_bigrams & t_bigrams) / len(q_bigrams)) if q_bigrams else 0.0
            exact_phrase = 0.25 if (len(q_norm) >= 5 and q_norm in " ".join(t_tokens)) else 0.0
            scores.append(round(0.65 * coverage + 0.25 * bigram_cov + exact_phrase, 6))
        return scores


class FastEmbedReranker:
    """Lazy-loading local ONNX Cross-Encoder reranker via fastembed."""

    def __init__(
        self,
        model_name: str,
        cache_dir: Path | None = None,
        *,
        providers: list[str] | None = None,
        threads: int | None = None,
    ) -> None:
        self._model_name = model_name
        self._cache_dir = str(cache_dir) if cache_dir else None
        self._providers = list(providers) if providers else None
        self._threads = threads
        self._model: Any = None
        self._lock = threading.RLock()

    @property
    def backend_name(self) -> str:
        return "fastembed"

    @property
    def model_name(self) -> str:
        return self._model_name

    def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                with contextlib.redirect_stdout(sys.stderr):
                    from fastembed.rerank.cross_encoder import TextCrossEncoder

                    kwargs: dict[str, Any] = {
                        "model_name": self._model_name,
                        "cache_dir": self._cache_dir,
                    }
                    if self._threads is not None:
                        kwargs["threads"] = self._threads
                    if self._providers is not None:
                        kwargs["providers"] = self._providers
                    try:
                        self._model = TextCrossEncoder(**kwargs)
                    except Exception:
                        if "providers" in kwargs:
                            kwargs.pop("providers")
                            self._model = TextCrossEncoder(**kwargs)
                        else:
                            raise
        return self._model

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        model = self._ensure_loaded()
        with contextlib.redirect_stdout(sys.stderr):
            return [float(score) for score in model.rerank(query, texts)]


class AutoRerankerProvider:
    """Selects fastembed ONNX cross-encoder lazily and falls back cleanly to lexical reranking."""

    def __init__(
        self,
        *,
        backend: str = "auto",
        model_name: str = "Xenova/ms-marco-MiniLM-L-6-v2",
        cache_dir: Path | None = None,
        providers: list[str] | None = None,
        threads: int | None = None,
    ) -> None:
        self._requested_backend = backend
        self._model_name = model_name
        self._cache_dir = cache_dir
        self._providers = list(providers) if providers else None
        self._threads = threads
        self._fallback = LexicalOverlapReranker()
        self._active: RerankerProvider | None = None
        self._fallback_reason: str | None = None
        self._lock = threading.RLock()

    def _resolve(self) -> RerankerProvider:
        if self._active is not None:
            return self._active
        with self._lock:
            if self._active is not None:
                return self._active
            if self._requested_backend == "none":
                self._active = NoOpReranker()
                return self._active
            if self._requested_backend == "lexical":
                self._active = self._fallback
                return self._active
            if importlib.util.find_spec("fastembed") is None:
                if self._requested_backend == "fastembed":
                    raise RuntimeError("fastembed is not installed.")
                self._fallback_reason = "fastembed not installed; using lexical overlap reranker."
                self._active = self._fallback
                return self._active
            self._active = FastEmbedReranker(
                self._model_name,
                cache_dir=self._cache_dir,
                providers=self._providers,
                threads=self._threads,
            )
            return self._active

    @property
    def fallback_reason(self) -> str | None:
        return self._fallback_reason

    @property
    def backend_name(self) -> str:
        return self._resolve().backend_name

    @property
    def model_name(self) -> str:
        return self._resolve().model_name

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        provider = self._resolve()
        # Protect non-Latin (e.g. Russian) queries from English-only WordPiece [UNK] cross-encoder noise
        if (
            self._requested_backend == "auto"
            and isinstance(provider, FastEmbedReranker)
            and _is_english_only_model(provider.model_name)
            and _has_non_latin_letters(query)
        ):
            return self._fallback.rerank(query, texts)
        try:
            return provider.rerank(query, texts)
        except Exception as exc:
            if self._requested_backend == "fastembed":
                raise
            with self._lock:
                self._fallback_reason = (
                    f"fastembed reranker unavailable ({type(exc).__name__}); degraded to lexical."
                )
                self._active = self._fallback
            return self._fallback.rerank(query, texts)

    def check_health(self) -> ComponentHealth:
        if self._requested_backend in {"none", "lexical"}:
            return ComponentHealth(name="reranker", status="ok", detail=f"{self._requested_backend} (configured)")
        if importlib.util.find_spec("fastembed") is not None and self._fallback_reason is None:
            return ComponentHealth(
                name="reranker",
                status="ok",
                detail=f"fastembed CrossEncoder ready (model={self._model_name}, lazy-loaded)",
            )
        return ComponentHealth(
            name="reranker",
            status="degraded",
            detail=self._fallback_reason or "fastembed not installed; using lexical fallback",
        )
