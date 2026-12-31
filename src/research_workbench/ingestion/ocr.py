"""Optional local ONNX OCR engine (rapidocr-onnxruntime) for scanned PDFs and document images."""

from __future__ import annotations

import contextlib
import importlib.util
import sys
import threading
from typing import Any

from research_workbench.domain import ComponentHealth, OcrEngine


class RapidOcrEngine:
    """Lazy-loading local ONNX OCR engine using rapidocr-onnxruntime (free, zero API keys)."""

    def __init__(self, *, enabled: bool = False) -> None:
        self._enabled = enabled
        self._engine: Any = None
        self._lock = threading.RLock()
        self._error_reason: str | None = None

    @property
    def backend_name(self) -> str:
        return "rapidocr_onnx"

    def is_installed(self) -> bool:
        return importlib.util.find_spec("rapidocr_onnxruntime") is not None

    def is_available(self) -> bool:
        return self._enabled and self.is_installed() and self._error_reason is None

    def _ensure_loaded(self) -> Any:
        if self._engine is not None:
            return self._engine
        with self._lock:
            if self._engine is None:
                with contextlib.redirect_stdout(sys.stderr):
                    from rapidocr_onnxruntime import RapidOCR

                    self._engine = RapidOCR()
        return self._engine

    def extract_text(self, image_bytes: bytes) -> str:
        if not self.is_available() or not image_bytes:
            return ""
        try:
            engine = self._ensure_loaded()
        except Exception as exc:
            self._error_reason = f"{type(exc).__name__}: {exc}"
            return ""
        try:
            with contextlib.redirect_stdout(sys.stderr):
                result, _ = engine(image_bytes)
        except Exception:
            # A single malformed/unreadable page image should not permanently disable OCR.
            return ""
        if not result:
            return ""
        lines: list[str] = []
        for item in result:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                text = str(item[1]).strip()
                if text:
                    lines.append(text)
        return "\n".join(lines).strip()

    def check_health(self) -> ComponentHealth:
        if not self._enabled:
            detail = (
                "Disabled by default (set RW_ENABLE_LOCAL_OCR=true to enable local ONNX OCR"
                + ("" if self.is_installed() else "; install extra `research-workbench-mcp[ocr]`")
                + ")."
            )
            return ComponentHealth(name="local_ocr", status="degraded", detail=detail)
        if not self.is_installed():
            return ComponentHealth(
                name="local_ocr",
                status="degraded",
                detail="RW_ENABLE_LOCAL_OCR=true, but `rapidocr-onnxruntime` is not installed.",
            )
        if self._error_reason:
            return ComponentHealth(
                name="local_ocr",
                status="degraded",
                detail=f"rapidocr_onnx failed: {self._error_reason}",
            )
        return ComponentHealth(
            name="local_ocr",
            status="ok",
            detail="rapidocr_onnx ready (lazy-loaded local ONNX OCR for scanned PDFs)",
        )


def build_ocr_engine(*, enabled: bool = False) -> OcrEngine:
    return RapidOcrEngine(enabled=enabled)
