"""Shared, offline issuer and pin policy for preflight, settings and relay."""
from __future__ import annotations

import ipaddress
import json
import re
from typing import NamedTuple
from urllib.parse import urlsplit


class RelayLimits(NamedTuple):
    connections: int
    seconds: int
    bytes: int


OIDC_RELAY_LIMITS = RelayLimits(2, 60, 8 * 1024 * 1024)
GENERATOR_RELAY_LIMITS = RelayLimits(2, 310, 32 * 1024 * 1024)
EMBEDDING_RELAY_LIMITS = RelayLimits(4, 310, 32 * 1024 * 1024)
RERANK_RELAY_LIMITS = RelayLimits(4, 310, 32 * 1024 * 1024)
MEDIA_ROLES = ("ASR", "ALIGNMENT", "TRANSLATION", "DIARIZATION")
# An admitted recording may be 5 GiB. Allow framing, transcript and reply bytes
# within one bounded TLS tunnel without granting another concurrent upload.
MEDIA_UPLOAD_RELAY_LIMITS = RelayLimits(1, 310, 5 * 1024**3 + 64 * 1024**2)
TRANSLATION_RELAY_LIMITS = RelayLimits(1, 310, 32 * 1024**2)
RELAY_LIMITS = {
    "OIDC": OIDC_RELAY_LIMITS, "GENERATOR": GENERATOR_RELAY_LIMITS,
    "EMBEDDING": EMBEDDING_RELAY_LIMITS, "RERANK": RERANK_RELAY_LIMITS,
    "ASR": MEDIA_UPLOAD_RELAY_LIMITS, "ALIGNMENT": MEDIA_UPLOAD_RELAY_LIMITS,
    "TRANSLATION": TRANSLATION_RELAY_LIMITS, "DIARIZATION": MEDIA_UPLOAD_RELAY_LIMITS,
}
RELAY_ADMISSION_HEADROOM = 4
RELAY_HEADER_CONNECTIONS = sum(limit.connections for limit in RELAY_LIMITS.values())
RELAY_HEADER_SECONDS = 10

_METADATA_IPV6 = (
    ipaddress.IPv6Address((0xfd00 << 112) | (0xec2 << 96) | 0x254),
    ipaddress.IPv6Address((0xfd20 << 112) | (0xce << 96) | 0x254),
)
_PINNABLE_PRIVATE_NETWORKS = (
    ipaddress.ip_network((int.from_bytes(bytes((10, 0, 0, 0))), 8)),
    ipaddress.ip_network((int.from_bytes(bytes((172, 16, 0, 0))), 12)),
    ipaddress.ip_network((int.from_bytes(bytes((192, 168, 0, 0))), 16)),
    ipaddress.ip_network((0xfc00 << 112, 7)),
)


def shared_relay_limits(roles):
    """A CONNECT authority shared by several roles must satisfy every role's ceiling."""
    limits = [RELAY_LIMITS[role] for role in roles]
    return RelayLimits(min(limit.connections for limit in limits),
                       min(limit.seconds for limit in limits),
                       min(limit.bytes for limit in limits))


class Denied(ValueError):
    pass


def pinnable(ip):
    # Only ordinary unicast public addresses, RFC1918 or IPv6 ULA may be pinned.
    # Explicit pins never authorize metadata/link-local/loopback/transition IPs.
    # Published AWS and Google IPv6 metadata endpoints are ULA; ordinary
    # private-address classification does not exclude these host services.
    if ip in _METADATA_IPV6:
        return False
    return public_ip(ip) or any(ip in network for network in _PINNABLE_PRIVATE_NETWORKS)


def public_ip(ip):
    return (ip.is_global and not ip.is_multicast and not ip.is_unspecified and not ip.is_reserved
            and not (isinstance(ip, ipaddress.IPv6Address)
                     and (ip.ipv4_mapped or ip.sixtofour or ip.teredo)))


def normalized_issuer(value):
    # Match application configuration trimming without accepting line controls.
    if not isinstance(value, str):
        raise Denied("invalid issuer")
    if any(character in value for character in ("\x00", "\r", "\n")):
        raise Denied("invalid issuer")
    return value.strip().rstrip("/")


def issuer_pins(value, issuer):
    if value == "":
        return frozenset()
    if not isinstance(value, str) or len(value) > 2048:
        raise Denied("invalid pins")
    data = json.loads(value, object_pairs_hook=_unique_fields)
    issuer = normalized_issuer(issuer)
    if issuer_authority(issuer) is None:
        raise Denied("invalid issuer-bound pins")
    if (not issuer or not isinstance(data, dict) or set(data) != {"issuer", "addresses"}
            or not isinstance(data["issuer"], str) or normalized_issuer(data["issuer"]) != issuer
            or not isinstance(data["addresses"], list)
            or not 1 <= len(data["addresses"]) <= 16):
        raise Denied("invalid issuer-bound pins")
    addresses = []
    for value in data["addresses"]:
        if not isinstance(value, str) or "/" in value or "%" in value:
            raise Denied("invalid pin")
        ip = ipaddress.ip_address(value)
        if not pinnable(ip):
            raise Denied("pin address denied")
        addresses.append(ip)
    if len(set(addresses)) != len(addresses):
        raise Denied("duplicate pins")
    return frozenset(addresses)


def authority(value: str) -> tuple[str, int]:
    # CONNECT uses an authority, never a URL, path, userinfo or wildcard.
    # Underscores occur in existing private issuer names accepted by HTTPX.
    # They remain literal characters in one exact configured authority.
    if not re.fullmatch(r"(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:]+\]):[0-9]{1,5}", value):
        raise Denied("invalid authority")
    parsed = urlsplit("//" + value)
    host, port = parsed.hostname, parsed.port
    if not host or not port or host.endswith('.') or '..' in host:
        raise Denied("invalid authority")
    # libc accepts historical integer/short/octal/hex IPv4 spellings. Never
    # interpret a numeric-looking parse failure as an ordinary DNS hostname.
    if re.fullmatch(r"(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+))*", host):
        try:
            if str(ipaddress.IPv4Address(host)) != host:
                raise ValueError()
        except ValueError:
            raise Denied("noncanonical numeric authority") from None
    return host.lower(), port


def ascii_hostname(host: str) -> str:
    if host.isascii():
        return host
    from . import _idna as idna
    try:
        # Match HTTPX's IDNA2008 encoding, preserving sharp-s hostname identity.
        return idna.encode(host.lower()).decode("ascii")
    except idna.IDNAError:
        raise Denied("invalid internationalized hostname") from None


def issuer_authority(value: str) -> tuple[str, int] | None:
    value = normalized_issuer(value)
    if not value:
        return None  # Local/Kerberos mode remains healthy and denies all CONNECTs.
    if len(value) > 1024 or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise Denied("invalid issuer")
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or '\\' in value
            or parsed.port == 0):
        raise Denied("invalid issuer")
    try:
        host = ascii_hostname(parsed.hostname)
    except Denied:
        raise Denied("invalid issuer hostname") from None
    return authority(f"{'[' + host + ']' if ':' in host else host}:{parsed.port or 443}")



def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Denied("duplicate pin field")
        result[key] = value
    return result


def validated_https_url(value, *, origin_only=False):
    authority_value = issuer_authority(value)
    if authority_value is None:
        raise Denied("missing HTTPS URL")
    candidate = normalized_issuer(value)
    if origin_only and urlsplit(candidate).path not in {"", "/"}:
        raise Denied("origin must not contain a path")
    host, _port = authority_value
    if host == "localhost":
        raise Denied("loopback host denied")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not pinnable(address):
        raise Denied("unsafe literal host denied")
    return candidate
