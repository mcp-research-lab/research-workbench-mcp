"""Charset-aware byte decoding for HTML and plain-text payloads (UTF-8, Windows-1251, etc.)."""

from __future__ import annotations

import codecs
import re

from charset_normalizer import from_bytes

_HEADER_CHARSET_RE = re.compile(r"charset\s*=\s*['\"]?([a-zA-Z0-9._-]+)", re.IGNORECASE)
_META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=\s*['\"]?\s*([a-zA-Z0-9._-]+)",
    re.IGNORECASE,
)


def _normalize_codec(name: str | None) -> str | None:
    if not name:
        return None
    cleaned = name.strip().strip("'\"").lower()
    if not cleaned:
        return None
    try:
        return codecs.lookup(cleaned).name
    except LookupError:
        return None


def _extract_header_charset(content_type: str) -> str | None:
    match = _HEADER_CHARSET_RE.search(content_type or "")
    return _normalize_codec(match.group(1)) if match else None


def _extract_html_meta_charset(raw: bytes) -> str | None:
    head = raw[:4096]
    match = _META_CHARSET_RE.search(head)
    if not match:
        return None
    try:
        candidate = match.group(1).decode("ascii", errors="ignore")
    except Exception:
        return None
    return _normalize_codec(candidate)


def decode_payload_bytes(
    raw: bytes,
    content_type: str = "",
    *,
    sniff_html_meta: bool = False,
) -> tuple[str, str]:
    """Decode raw HTTP bytes to Unicode text while preserving legacy encodings (e.g. windows-1251).

    Returns `(decoded_text, detected_encoding_name)`.
    """
    if not raw:
        return "", "utf-8"

    # 1. Explicit BOM takes highest priority
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace"), "utf-16"

    header_enc = _extract_header_charset(content_type)
    meta_enc = _extract_html_meta_charset(raw) if sniff_html_meta else None

    # 2. Prefer explicit non-latin1 HTTP header; if header is absent or legacy iso-8859-1, prefer HTML meta
    candidates: list[str] = []
    if header_enc and header_enc not in {"iso8859-1", "latin-1"}:
        candidates.append(header_enc)
    if meta_enc and meta_enc not in candidates:
        candidates.append(meta_enc)
    if header_enc and header_enc not in candidates:
        candidates.append(header_enc)

    for enc in candidates:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue

    # 3. Strict UTF-8 check before statistical detection
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass

    # 4. Statistical charset detection via charset-normalizer (handles unlabelled cp1251/koi8-r/etc.)
    best = from_bytes(raw).best()
    if best is not None:
        return str(best), best.encoding

    # 5. Last resort with declared candidate or UTF-8 replacement
    fallback_enc = candidates[0] if candidates else "utf-8"
    return raw.decode(fallback_enc, errors="replace"), fallback_enc
