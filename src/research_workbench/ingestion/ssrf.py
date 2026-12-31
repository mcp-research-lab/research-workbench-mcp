"""SSRF protection guard for outbound HTTP/browser fetching."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

from research_workbench.domain import SSRFBlockedError, ValidationError

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata",
    }
)
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")


def _default_dns_resolver(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and isinstance(sockaddr[0], str) and sockaddr[0] not in ips:
            ips.append(sockaddr[0])
    return ips


def _is_non_public_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_url(
    url: str,
    *,
    allow_private: bool = False,
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """Validate URL scheme, syntax, and (unless allow_private=True) non-private destination IPs."""
    raw = url.strip()
    if not raw:
        raise ValidationError("URL cannot be empty.")

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise SSRFBlockedError(
            f"Unsupported URL scheme '{scheme or '<empty>'}'. Only http and https are allowed.",
            details={"url": raw, "scheme": scheme},
        )

    if parts.username or parts.password:
        raise SSRFBlockedError(
            "Embedded credentials in URLs are forbidden.",
            details={"url": raw},
        )

    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValidationError(f"URL is missing a hostname: '{raw}'.")

    if allow_private:
        return raw

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
        raise SSRFBlockedError(
            f"Access to internal/local hostname '{hostname}' is blocked by SSRF policy.",
            details={"hostname": hostname},
        )

    # Check literal IP first
    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_non_public_ip(str(ip_obj)):
            raise SSRFBlockedError(
                f"Access to non-public IP '{ip_obj}' is blocked by SSRF policy.",
                details={"ip": str(ip_obj)},
            )
        return raw

    resolver = dns_resolver or _default_dns_resolver
    try:
        resolved_ips = resolver(hostname)
    except OSError as exc:
        raise SSRFBlockedError(
            f"Could not resolve hostname '{hostname}': {exc}",
            details={"hostname": hostname},
        ) from exc

    if not resolved_ips:
        raise SSRFBlockedError(
            f"Hostname '{hostname}' did not resolve to any IP address.",
            details={"hostname": hostname},
        )

    for ip_str in resolved_ips:
        if _is_non_public_ip(ip_str):
            raise SSRFBlockedError(
                f"Hostname '{hostname}' resolved to non-public IP '{ip_str}', blocked by SSRF policy.",
                details={"hostname": hostname, "ip": ip_str},
            )

    return raw
