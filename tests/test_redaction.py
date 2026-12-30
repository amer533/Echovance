"""Shared import-time redaction (feedback/redaction.py): one implementation, unchanged rules, no Django."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from feedback import redaction
from feedback.services import imports


def test_import_and_outbound_redaction_share_one_implementation():
    from feedback.ai import privacy
    assert imports.redact_pii is redaction.redact_pii  # compatibility import for existing callers
    assert privacy.redact_pii is redaction.redact_pii
    assert privacy._EMAIL_RE is redaction.EMAIL_RE and privacy._PHONE_RE is redaction.PHONE_RE


@pytest.mark.parametrize("text, expected", [
    ("mail a.b+c@x.co.uk now", "mail [email] now"),
    ("call +1 (555) 123-4567", "call [phone]"),
    ("version 8.4.12 costs 9.99", "version 8.4.12 costs 9.99"),
    ("12345678 stays, 123456789 goes", "12345678 stays, [phone] goes"),
])
def test_redact_pii_rules(text, expected):
    assert redaction.redact_pii(text) == expected


def test_redaction_module_has_no_django_dependency():
    root = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
    code = ("import sys; from feedback.redaction import redact_pii; "
            "assert redact_pii('x@y.io') == '[email]'; "
            "assert not any(m == 'django' or m.startswith('django.') for m in sys.modules), 'django imported'")
    subprocess.run([sys.executable, "-c", code], cwd=root, env=env, check=True)
