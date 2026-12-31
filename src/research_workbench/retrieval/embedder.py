"""Local embedding providers: ONNX FastEmbed with deterministic offline RU/EN fallback."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import math
import platform
import re
import sys
import threading
from pathlib import Path
from typing import Any

from research_workbench.domain import ComponentHealth, EmbeddingProvider

_WORD_RE = re.compile(r"[\w]+", re.UNICODE)


def detect_onnx_providers() -> list[str]:
    """Return available ONNX Runtime execution providers without touching stdout."""
    if importlib.util.find_spec("onnxruntime") is None:
        return []
    try:
        with contextlib.redirect_stdout(sys.stderr):
            import onnxruntime as ort

            return [str(p) for p in ort.get_available_providers()]
    except Exception:
        return []


class HashedNgramEmbedder:
    """Fast, offline, zero-download deterministic word + char-3gram hashed embedder (RU + EN)."""

    def __init__(self, dimension: int = 256) -> None:
        self._dim = dimension

    @property
    def backend_name(self) -> str:
        return "lexical_hash"

    @property
    def model_name(self) -> str:
        return f"hashed-ngram-{self._dim}"

    @property
    def dimension(self) -> int:
        return self._dim

    def _encode_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        tokens = _WORD_RE.findall(text.lower())
        if not tokens:
            return vec

        features: list[tuple[str, float]] = []
        for tok in tokens:
            features.append((f"w:{tok}", 2.0))
            if len(tok) >= 4:
                padded = f"^{tok}$"
                for i in range(len(padded) - 2):
                    features.append((f"c:{padded[i : i + 3]}", 0.6))

        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            raw_int = int.from_bytes(digest, "little")
            idx = raw_int % self._dim
            sign = 1.0 if (raw_int & 1) == 0 else -1.0
            vec[idx] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return vec

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._encode_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._encode_one(text)


class FastEmbedProvider:
    """Lazy-loading local ONNX CPU/accelerator embedding provider via fastembed."""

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
        self._dim: int = 384
        self._lock = threading.RLock()

    @property
    def backend_name(self) -> str:
        return "fastembed"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return self._dim

    def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                with contextlib.redirect_stdout(sys.stderr):
                    from fastembed import TextEmbedding

                    kwargs: dict[str, Any] = {
                        "model_name": self._model_name,
                        "cache_dir": self._cache_dir,
                    }
                    if self._threads is not None:
                        kwargs["threads"] = self._threads
                    if self._providers is not None:
                        kwargs["providers"] = self._providers
                    try:
                        self._model = TextEmbedding(**kwargs)
                    except Exception:
                        if "providers" in kwargs:
                            kwargs.pop("providers")
                            self._model = TextEmbedding(**kwargs)
                        else:
                            raise
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._ensure_loaded()
        with contextlib.redirect_stdout(sys.stderr):
            vectors = [vec.tolist() for vec in model.embed(texts)]
        if vectors:
            self._dim = len(vectors[0])
        return vectors

    def embed_query(self, text: str) -> list[float]:
        model = self._ensure_loaded()
        with contextlib.redirect_stdout(sys.stderr):
            if hasattr(model, "query_embed"):
                raw_vec = next(iter(model.query_embed([text]))).tolist()
            else:
                raw_vec = next(iter(model.embed([text]))).tolist()
        vec: list[float] = [float(x) for x in raw_vec]
        self._dim = len(vec)
        return vec


class AutoEmbeddingProvider:
    """Selects fastembed ONNX lazily and gracefully falls back to HashedNgramEmbedder if offline."""

    def __init__(
        self,
        *,
        backend: str = "auto",
        model_name: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        cache_dir: Path | None = None,
        providers: list[str] | None = None,
        threads: int | None = None,
    ) -> None:
        self._requested_backend = backend
        self._model_name = model_name
        self._cache_dir = cache_dir
        self._providers = list(providers) if providers else None
        self._threads = threads
        self._fallback = HashedNgramEmbedder()
        self._active: EmbeddingProvider | None = None
        self._fallback_reason: str | None = None
        self._lock = threading.RLock()

    def _resolve(self) -> EmbeddingProvider:
        if self._active is not None:
            return self._active
        with self._lock:
            if self._active is not None:
                return self._active

            if self._requested_backend == "lexical_hash":
                self._active = self._fallback
                return self._active

            if importlib.util.find_spec("fastembed") is None:
                if self._requested_backend == "fastembed":
                    raise RuntimeError(
                        "fastembed is not installed (`pip install 'research-workbench-mcp[semantic]'`)."
                    )
                self._fallback_reason = "fastembed extra not installed; using offline hashed-ngram embeddings."
                self._active = self._fallback
                return self._active

            self._active = FastEmbedProvider(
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

    @property
    def dimension(self) -> int:
        return self._resolve().dimension

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        provider = self._resolve()
        try:
            return provider.embed_documents(texts)
        except Exception as exc:
            if self._requested_backend == "fastembed":
                raise
            with self._lock:
                self._fallback_reason = (
                    f"fastembed unavailable ({type(exc).__name__}); degraded to hashed-ngram."
                )
                self._active = self._fallback
            return self._fallback.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        provider = self._resolve()
        try:
            return provider.embed_query(text)
        except Exception as exc:
            if self._requested_backend == "fastembed":
                raise
            with self._lock:
                self._fallback_reason = (
                    f"fastembed unavailable ({type(exc).__name__}); degraded to hashed-ngram."
                )
                self._active = self._fallback
            return self._fallback.embed_query(text)

    def check_health(self) -> ComponentHealth:
        has_fe = importlib.util.find_spec("fastembed") is not None
        if self._requested_backend == "lexical_hash":
            return ComponentHealth(name="embedder", status="ok", detail="lexical_hash (configured)")
        if has_fe and self._fallback_reason is None:
            avail = detect_onnx_providers()
            arch = f"{platform.system()}/{platform.machine()}"
            prov_info = f", ort_providers={avail}" if avail else ""
            return ComponentHealth(
                name="embedder",
                status="ok",
                detail=f"fastembed ONNX ready (model={self._model_name}, {arch}{prov_info}, lazy-loaded)",
            )
        return ComponentHealth(
            name="embedder",
            status="degraded",
            detail=self._fallback_reason or "fastembed not installed; using offline lexical_hash fallback",
        )
