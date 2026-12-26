"""One place that decides what a secret looks like.

The same patterns guard the audit log, the server log and anything returned to a
client, so a value masked in one place cannot leak through another.
"""

import re

_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"AKIA[0-9A-Z]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)(?:api[_-]?key|token|password|secret)\s*[=:]\s*\S+"),
    re.compile(r"(?i)https?://[^\s:@/]+:[^\s@/]+@"),  # credentials in a URL
]

MASK = "***"


def redact(text):
    """Mask anything that looks like a credential."""
    if text is None:
        return None
    cleaned = str(text)
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub(MASK, cleaned)
    return cleaned
