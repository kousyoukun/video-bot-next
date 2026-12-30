from __future__ import annotations

import ipaddress
import re
from typing import Iterable, Optional, Tuple
from urllib.parse import urlparse

YOUTUBE_DOMAINS = {"youtube.com", "youtu.be", "m.youtube.com"}
X_DOMAINS = {"x.com", "twitter.com", "mobile.twitter.com", "t.co"}

_PLATFORM_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

QUALITY_PRESETS = ("max", "2160p", "1440p", "1080p", "720p", "480p", "360p")


def _normalise_host(host: str) -> str:
    host = host.lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def detect_platform(url: str) -> Optional[str]:
    """Return 'youtube' / 'x' for known hosts, otherwise the normalised hostname."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = _normalise_host(parsed.hostname or "")
    if host in YOUTUBE_DOMAINS:
        return "youtube"
    if host in X_DOMAINS:
        return "x"
    return host or None


def normalize_platform_name(value: str) -> Optional[str]:
    """Normalise a user-supplied platform name or URL to a safe Redis key token."""
    text = (value or "").strip().lower()
    if not text:
        return None
    if "://" in text:
        try:
            text = urlparse(text).hostname or ""
        except ValueError:
            return None
    text = _normalise_host(text).rstrip(".")
    if not text or not _PLATFORM_RE.match(text):
        return None
    return text


def is_private_host(host: str) -> bool:
    host = (host or "").strip("[]").lower()
    if not host:
        return True
    if host in ("localhost", "localhost.localdomain"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or ip.is_multicast
    )


def _platform_allowed(
    platform: str, host: str, supported: Iterable[str]
) -> bool:
    for item in supported:
        allowed = _normalise_host(str(item))
        if not allowed:
            continue
        if platform == allowed or host == allowed or host.endswith("." + allowed):
            return True
    return False


def validate_download_url(
    url: str, supported: Iterable[str] = ()
) -> Tuple[Optional[str], Optional[str]]:
    """Validate a submitted URL. Returns (platform, error_message).

    An empty ``supported`` whitelist allows any public host supported by yt-dlp.
    """
    text = (url or "").strip()
    if not text or len(text) > 2048:
        return None, "链接为空或过长"
    try:
        parsed = urlparse(text)
    except ValueError:
        return None, "链接格式非法"
    if parsed.scheme not in ("http", "https"):
        return None, "仅支持 http/https 链接"
    host = parsed.hostname or ""
    if not host:
        return None, "链接缺少域名"
    if is_private_host(host):
        return None, "禁止访问内网或本地地址"
    platform = detect_platform(text)
    if not platform:
        return None, "无法识别链接平台"
    whitelist = tuple(supported or ())
    if whitelist and not _platform_allowed(platform, _normalise_host(host), whitelist):
        return None, "当前配置不支持该平台（%s）" % platform
    return platform, None


def normalize_cookie_content(content: str) -> str:
    """Convert whitespace-separated 7-column cookie lines to tab-separated Netscape format.

    Some exporters/clients replace tabs with spaces; yt-dlp only accepts tabs.
    Lines that already contain tabs or have an unexpected field count are left untouched.
    """
    if not isinstance(content, str):
        return content
    out = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            out.append("")
            continue
        if stripped.startswith("#"):
            out.append(line)
            continue
        if "\t" in line:
            out.append(line)
            continue
        parts = stripped.split()
        if len(parts) == 7:
            out.append("\t".join(parts))
        else:
            out.append(line)
    normalized = "\n".join(out)
    if content.endswith("\n") and not normalized.endswith("\n"):
        normalized += "\n"
    return normalized


def validate_cookie_content(content: str, max_bytes: int) -> Optional[str]:
    """Validate Netscape cookie content. Returns error message or None."""
    if content is None:
        return "Cookies 内容为空"
    if not isinstance(content, str):
        return "Cookies 内容必须是文本"
    stripped = content.strip()
    if not stripped:
        return "Cookies 内容为空"
    if len(content.encode("utf-8")) > max_bytes:
        return "Cookies 内容超过大小上限"
    valid_lines = 0
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if len(line.split("\t")) >= 7:
            valid_lines += 1
    if valid_lines == 0:
        return "Cookies 格式非法，需为 Netscape 格式（制表符分隔的 7 列）"
    return None


def parse_quality(value: str) -> Optional[int]:
    """Parse quality preset. 'max' -> None (no cap), '1080p' -> 1080."""
    text = (value or "").strip().lower()
    if text == "max":
        return None
    if text not in QUALITY_PRESETS:
        raise ValueError("invalid quality preset: %s" % value)
    return int(text[:-1])


def quality_height(value: str) -> Optional[int]:
    return parse_quality(value)
