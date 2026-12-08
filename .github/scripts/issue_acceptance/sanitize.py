"""Untrusted text normalization, nonce-delimiter isolation, and secret redaction."""

from __future__ import annotations

import re
import secrets
import unicodedata

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
NONCE_MARKER_RE = re.compile(r"<<<\s*(?:END_)?UNTRUSTED_DATA_[A-Za-z0-9_:-]+>>>", re.IGNORECASE)
SECRET_PATTERNS = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{12,}=*"),
]


def generate_nonce() -> str:
    """Return a fresh per-run cryptographically random nonce."""
    return secrets.token_hex(16)


def strip_html_comments_and_controls(text: str) -> str:
    """Normalize Unicode, strip HTML comments, bidi overrides, and control characters."""
    normalized = unicodedata.normalize("NFKC", text or "")
    without_comments = HTML_COMMENT_RE.sub(" ", normalized)
    cleaned_chars: list[str] = []
    for ch in without_comments:
        code = ord(ch)
        if ch in ("\n", "\t"):
            cleaned_chars.append(ch)
        elif code < 0x20 or code == 0x7F:
            continue
        elif 0x200B <= code <= 0x200F or 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069:
            continue
        else:
            cleaned_chars.append(ch)
    return "".join(cleaned_chars).replace("\r\n", "\n").replace("\r", "\n")


def redact_secrets(text: str) -> str:
    """Redact common credential/token patterns before outbound transfer or logging."""
    result = text
    for pattern in SECRET_PATTERNS:
        result = pattern.sub("[REDACTED_SECRET]", result)
    return result


def neutralize_delimiter_collisions(text: str, nonce: str) -> str:
    """Neutralize any literal occurrences of nonce delimiters inside untrusted text."""
    sanitized = NONCE_MARKER_RE.sub("[NEUTRALIZED_DELIMITER]", text)
    if nonce and nonce in sanitized:
        sanitized = sanitized.replace(nonce, "[NEUTRALIZED_NONCE]")
    return sanitized


def wrap_untrusted(field_name: str, text: str, nonce: str, max_chars: int = 8000) -> str:
    """Clean, redact, truncate, and wrap an untrusted field in a randomized nonce envelope."""
    safe_field = re.sub(r"[^a-zA-Z0-9_.-]+", "_", field_name)
    cleaned = strip_html_comments_and_controls(text)
    cleaned = redact_secrets(cleaned)
    cleaned = neutralize_delimiter_collisions(cleaned, nonce)
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + "\n[truncated]"
    return (
        f"<<<UNTRUSTED_DATA_{nonce}:{safe_field}>>>\n"
        f"{cleaned}\n"
        f"<<<END_UNTRUSTED_DATA_{nonce}:{safe_field}>>>"
    )
