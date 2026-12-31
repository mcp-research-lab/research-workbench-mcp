"""Thread-safe, warning-safe, stdout-safe lazy loader for PyMuPDF (fitz)."""

from __future__ import annotations

import contextlib
import sys
import threading
import warnings
from typing import Any

PYMUPDF_LOCK = threading.RLock()
_PYMUPDF_MOD: Any | None = None


def load_pymupdf() -> Any:
    """Import pymupdf lazily without triggering SWIG -W error SIGSEGV or stdout noise.

    PyMuPDF's SWIG C-extension emits a C-level DeprecationWarning during PyInit__mupdf
    on Python 3.11/3.12 (notably macOS ARM64). When `-W error` converts that warning to
    an exception inside C extension initialization, SWIG aborts with SIGSEGV (PyMuPDF #4392).
    """
    global _PYMUPDF_MOD
    if _PYMUPDF_MOD is not None:
        return _PYMUPDF_MOD
    with PYMUPDF_LOCK:
        if _PYMUPDF_MOD is None:
            with warnings.catch_warnings(), contextlib.redirect_stdout(sys.stderr):
                warnings.simplefilter("ignore")
                import pymupdf

            _PYMUPDF_MOD = pymupdf
    return _PYMUPDF_MOD
