"""Pure stdlib normalization and identifier validation utilities."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from research_workbench.domain.errors import ValidationError

_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAM_NAMES = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src"})
_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_LEGACY_ARXIV_ARCHIVES = (
    r"(?:astro-ph|cond-mat|gr-qc|hep-ex|hep-lat|hep-ph|hep-th|math-ph|"
    r"nlin|nucl-ex|nucl-th|physics|quant-ph|math|cs|q-bio|q-fin|stat)"
    r"(?:\.[a-z]{2})?"
)
_ARXIV_ID_CORE = rf"(?:\d{{2}}(?:0[1-9]|1[0-2])\.\d{{4,5}}(?:v\d+)?|{_LEGACY_ARXIV_ARCHIVES}/\d{{7}}(?:v\d+)?)"
_ARXIV_CONTEXT_RE = re.compile(
    rf"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:|10\.48550/arxiv\.)({_ARXIV_ID_CORE})(?:\.pdf)?(?=$|[/?#\s.,;)\]])",
    re.IGNORECASE,
)
_ARXIV_BARE_RE = re.compile(rf"^{_ARXIV_ID_CORE}$", re.IGNORECASE)


def canonicalize_url(url: str) -> str:
    """Normalize URL (or file:// URI) for cross-provider deduplication and idempotent ingestion."""
    raw = url.strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    if scheme == "file":
        path = re.sub(r"/{2,}", "/", parts.path or "/")
        # Normalize Windows drive letter casing (/d:/... -> /D:/...)
        if len(path) >= 3 and path[0] == "/" and path[1].isalpha() and path[2] == ":":
            path = f"/{path[1].upper()}{path[2:]}"
        if path != "/" and path.endswith("/"):
            path = path[:-1]
        return urlunsplit(("file", (parts.netloc or "").lower(), path, "", ""))

    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    formatted_host = f"[{host}]" if ":" in host else host
    netloc = f"{formatted_host}:{port}" if port else formatted_host

    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/" and path.endswith("/"):
        path = path[:-1]

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES)
        and k.lower() not in _TRACKING_PARAM_NAMES
    ]
    filtered_query.sort()
    query = urlencode(filtered_query)
    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_doi(raw: str | None) -> str | None:
    """Extract lowercase canonical DOI string without URL prefix."""
    if not raw:
        return None
    cleaned = raw.strip()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi:",
    ):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    cleaned = cleaned.strip().rstrip(".")
    return cleaned.lower() if cleaned else None


def extract_arxiv_id(raw: str | None, *, strip_version: bool = True) -> str | None:
    """Extract canonical arXiv identifier from an arXiv ID, arXiv DOI, or arXiv URL."""
    if not raw:
        return None
    cleaned = raw.strip()
    match = _ARXIV_CONTEXT_RE.search(cleaned)
    if match:
        arxiv_id = match.group(1)
    else:
        bare = cleaned[:-4] if cleaned.lower().endswith(".pdf") else cleaned
        if not _ARXIV_BARE_RE.fullmatch(bare):
            return None
        arxiv_id = bare
    if strip_version:
        arxiv_id = re.sub(r"v\d+$", "", arxiv_id, flags=re.IGNORECASE)
    return arxiv_id


def has_cyrillic(text: str) -> bool:
    return any("\u0400" <= ch <= "\u04ff" for ch in text)


def is_windows_reserved_name(name: str) -> bool:
    """Return True if the filename stem matches a Windows reserved device name."""
    stem = name.split(".", 1)[0].strip().upper()
    return stem in _WINDOWS_RESERVED_NAMES


def validate_session_id(session_id: str) -> str:
    """Validate that a session_id is a safe, collision-free, cross-platform slug."""
    cleaned = session_id.strip()
    if (
        not cleaned
        or ".." in cleaned
        or cleaned.endswith(".")
        or not _SESSION_ID_RE.fullmatch(cleaned)
        or is_windows_reserved_name(cleaned)
    ):
        raise ValidationError(
            f"Invalid session_id '{session_id}': must be 1-80 characters matching "
            "'[A-Za-z0-9][A-Za-z0-9._-]*' without '..' sequences, trailing dots, "
            "or reserved OS device names.",
            details={"session_id": session_id},
        )
    return cleaned
