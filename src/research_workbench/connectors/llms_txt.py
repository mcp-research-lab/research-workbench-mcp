"""llms.txt and llms-full.txt discovery & structured Markdown index parser."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from research_workbench.domain import (
    ContentFetcher,
    LlmsTxtEntry,
    LlmsTxtResult,
    SSRFBlockedError,
    WorkbenchError,
)

_LINK_RE = re.compile(r"^\s*[-*]\s+\[([^\]]+)\]\(([^)]+)\)(?:\s*[:—–-]\s*(.*))?$")


def parse_llms_txt(content: str, *, base_url: str, found_url: str) -> LlmsTxtResult:
    """Parse an llms.txt Markdown index into structured sections and link entries."""
    title = ""
    summary_lines: list[str] = []
    entries: list[LlmsTxtEntry] = []
    current_section = ""

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# ") and not title:
            title = line[2:].strip()
            continue
        if line.startswith("> ") and not entries:
            summary_lines.append(line[2:].strip())
            continue
        if line.startswith("## "):
            current_section = line[3:].strip()
            continue
        match = _LINK_RE.match(raw_line)
        if match:
            link_title = match.group(1).strip()
            raw_href = match.group(2).strip()
            desc = (match.group(3) or "").strip()
            resolved = urljoin(found_url, raw_href)
            entries.append(
                LlmsTxtEntry(
                    section=current_section,
                    title=link_title,
                    url=resolved,
                    description=desc,
                )
            )

    preview = content[:1200] + ("…" if len(content) > 1200 else "")
    return LlmsTxtResult(
        base_url=base_url,
        found_url=found_url,
        title=title,
        summary=" ".join(summary_lines).strip(),
        entries=entries,
        raw_preview=preview,
    )


class LlmsTxtDiscoverer:
    """Probes documentation websites for /llms.txt, /llms-full.txt, or /.well-known/llms.txt."""

    def __init__(self, fetcher: ContentFetcher) -> None:
        self._fetcher = fetcher

    async def discover(self, url_or_domain: str, *, prefer_full: bool = False) -> LlmsTxtResult:
        raw = url_or_domain.strip()
        if not raw.startswith(("http://", "https://")):
            raw = f"https://{raw}"
        parts = urlsplit(raw)
        origin = f"{parts.scheme}://{parts.netloc}"

        candidates = (
            [f"{origin}/llms-full.txt", f"{origin}/llms.txt", f"{origin}/.well-known/llms.txt"]
            if prefer_full
            else [f"{origin}/llms.txt", f"{origin}/llms-full.txt", f"{origin}/.well-known/llms.txt"]
        )
        # If user passed a direct llms.txt URL or subpath, probe that first without duplicating filenames
        if parts.path and parts.path != "/":
            sub = parts.path.rstrip("/")
            if sub.lower().endswith(("/llms.txt", "/llms-full.txt")):
                candidates.insert(0, f"{origin}{sub}")
            else:
                candidates.insert(0, f"{origin}{sub}/llms.txt")
        candidates = list(dict.fromkeys(candidates))

        warnings: list[str] = []
        for candidate in candidates:
            try:
                payload = await self._fetcher.fetch(candidate)
            except SSRFBlockedError:
                raise
            except WorkbenchError as exc:
                warnings.append(f"{candidate}: {exc.code} ({exc.message})")
                continue
            if payload.status_code != 200:
                continue
            ctype = payload.content_type.lower()
            if "html" in ctype:
                # Many SPAs return HTTP 200 HTML 404 shells for unknown paths
                warnings.append(f"{candidate}: returned HTML instead of text/markdown; skipped.")
                continue
            text = payload.content_bytes.decode("utf-8", errors="replace").strip()
            if not text or "<html" in text[:400].lower():
                warnings.append(f"{candidate}: body looks like HTML shell; skipped.")
                continue
            parsed = parse_llms_txt(text, base_url=origin, found_url=payload.final_url)
            parsed.warnings.extend(warnings)
            return parsed

        return LlmsTxtResult(
            base_url=origin,
            found_url=None,
            warnings=warnings or ["No llms.txt or llms-full.txt manifest found at probed paths."],
        )
