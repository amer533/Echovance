"""Import-time PII redaction shared by CSV ingestion (services/imports.py) and outbound redaction
(ai/privacy.py). Pure functions with no Django dependency, so offline scripts can use the same rules.

Rules: e-mail addresses -> [email]; digit sequences that contain at least 9 digits (phone/card-like) ->
[phone]. Shorter numbers (app versions, prices, years) are kept.
"""
from __future__ import annotations

import re

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")
MIN_PHONE_DIGITS = 9


def is_phone_like(candidate: str) -> bool:
    return sum(c.isdigit() for c in candidate) >= MIN_PHONE_DIGITS


def redact_pii(text: str) -> str:
    text = EMAIL_RE.sub("[email]", text)
    # Only sequences with >= 9 digits are treated as phone/card numbers (keeps app versions, prices).
    return PHONE_RE.sub(lambda m: "[phone]" if is_phone_like(m.group()) else m.group(), text)
