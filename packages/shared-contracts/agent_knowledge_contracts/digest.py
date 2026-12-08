"""Canonical JSON serialization and SHA-256 digest helpers."""

import hashlib
import json


def canonical_json(value):
    """Serialize a JSON-compatible value canonically without NaN/Infinity."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_hex(value):
    """Return the lowercase hex SHA-256 digest of bytes, str, or canonical JSON."""
    if isinstance(value, bytes):
        raw = value
    elif isinstance(value, str):
        raw = value.encode("utf-8")
    else:
        raw = canonical_json(value).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def canonical_digest(value):
    """Return a prefixed SHA-256 digest string ('sha256:...')."""
    return f"sha256:{sha256_hex(value)}"
