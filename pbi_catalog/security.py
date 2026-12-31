"""
Security, secret redaction, and PII anonymization utilities.
Ensures API keys, tokens, SAS signatures, and passwords never leak into HTML pages or MCP responses.
"""

from __future__ import annotations

import hashlib
import html
import re

SECRET_KV_RE = re.compile(
    r'(?i)\b((?:api[_-]?)?key|token|access_token|refresh_token|apikey|password|passwd|pwd|secret|client_secret|sig|signature|accountkey|fedauth|rtfa|spoidcrl|x-requestdigest)'
    r'(\s*[=:]\s*["\']?)([^&"\'\s;,)\]]+)'
)
BEARER_RE = re.compile(r'(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{12,}')
CONN_PWD_RE = re.compile(r'(?i)(Pwd|Password)\s*=\s*([^;"\']+)')


def mask_secrets(value: str | None) -> str:
    """Redact credentials, tokens, and API keys from M code, DAX, URLs, and logs."""
    if not value:
        return ""
    text = str(value)
    text = SECRET_KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    text = BEARER_RE.sub(lambda m: f"{m.group(1)}***", text)
    text = CONN_PWD_RE.sub(lambda m: f"{m.group(1)}=***", text)
    return text


def esc(value: object) -> str:
    """HTML-escape after redacting any embedded secrets."""
    return html.escape(mask_secrets("" if value is None else str(value)))


def slugify(value: str) -> str:
    """Turn a model, table, or measure name into a clean URL/HTML anchor slug."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return cleaned or "item"


def anchor_id(prefix: str, *parts: str) -> str:
    """HTML id for a table or measure. Names that lose characters in the slug ('Sales %') get a short hash, so 'Sales' keeps its own id."""
    base = prefix + slugify("-".join(p or "" for p in parts))
    if any(slugify(p).replace("-", " ") != (p or "").lower() for p in parts):
        base += "-" + hashlib.sha1("\x1f".join(p or "" for p in parts).lower().encode("utf-8")).hexdigest()[:6]
    return base


def old_anchor_attr(prefix: str, *parts: str) -> str:
    """` data-old-id="..."` with the id used before v1.3.1 when that was different, so saved links keep working."""
    old = prefix + slugify("-".join(p or "" for p in parts))
    return "" if old == anchor_id(prefix, *parts) else f' data-old-id="{old}"'


def safe_filename(value: str) -> str:
    """Sanitize a string for cross-platform filesystem filenames."""
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", (value or "").strip())
    return cleaned[:120] or "unnamed"
