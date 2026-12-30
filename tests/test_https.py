"""Production HTTPS settings: opt-in redirect/HSTS, explicit proxy trust, localhost unchanged.

Settings are parsed in a subprocess with a fully controlled environment (the developer's .env never decides the
outcome); middleware behaviour is checked with synthetic requests through the test client.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LOGIN = "/accounts/login/"
HTTPS_VARS = ("DJANGO_SECURE_SSL_REDIRECT", "DJANGO_SECURE_HSTS_SECONDS", "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
              "DJANGO_SECURE_HSTS_PRELOAD", "DJANGO_TRUST_X_FORWARDED_PROTO")


def load_settings(**env):
    base = {k: v for k, v in os.environ.items() if k not in HTTPS_VARS}
    # Explicit empty values win over anything a local .env would set (python-dotenv never overrides).
    base.update({k: "" for k in HTTPS_VARS}, DJANGO_SECRET_KEY="test-only-secret", DJANGO_DEBUG="False", **env)
    code = ("import json; from config import settings as s; print(json.dumps({k: getattr(s, k, None) for k in "
            "['SECURE_SSL_REDIRECT', 'SECURE_HSTS_SECONDS', 'SECURE_HSTS_INCLUDE_SUBDOMAINS', 'SECURE_HSTS_PRELOAD', "
            "'SECURE_PROXY_SSL_HEADER', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE']}))")
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=base, capture_output=True, text=True)


def test_defaults_keep_plain_http_and_trust_no_proxy():
    out = load_settings(DJANGO_SECURE_HSTS_SECONDS="0")
    s = json.loads(out.stdout)
    assert s["SECURE_SSL_REDIRECT"] is False and s["SECURE_HSTS_SECONDS"] == 0
    assert s["SECURE_PROXY_SSL_HEADER"] is None and s["SECURE_HSTS_PRELOAD"] is False


def test_production_values_come_from_the_environment():
    out = load_settings(DJANGO_SECURE_SSL_REDIRECT="True", DJANGO_SECURE_HSTS_SECONDS="3600",
                        DJANGO_TRUST_X_FORWARDED_PROTO="True")
    s = json.loads(out.stdout)
    assert s["SECURE_SSL_REDIRECT"] is True and s["SECURE_HSTS_SECONDS"] == 3600
    assert s["SECURE_HSTS_INCLUDE_SUBDOMAINS"] is False  # never assumed for an unknown domain
    assert s["SECURE_PROXY_SSL_HEADER"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    assert s["SESSION_COOKIE_SECURE"] is True and s["CSRF_COOKIE_SECURE"] is True


def test_hsts_preload_needs_subdomains_and_a_year():
    out = load_settings(DJANGO_SECURE_HSTS_SECONDS="3600", DJANGO_SECURE_HSTS_PRELOAD="True")
    assert out.returncode != 0 and "DJANGO_SECURE_HSTS_PRELOAD requires" in out.stderr
    ok = load_settings(DJANGO_SECURE_HSTS_SECONDS="31536000", DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS="True",
                       DJANGO_SECURE_HSTS_PRELOAD="True")
    assert ok.returncode == 0 and json.loads(ok.stdout)["SECURE_HSTS_PRELOAD"] is True


# ------------------------------------------------------------------ middleware behaviour (synthetic requests)
@pytest.fixture
def production(settings):
    settings.SECURE_SSL_REDIRECT = True
    settings.SECURE_HSTS_SECONDS = 3600
    settings.SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    settings.SECURE_HSTS_PRELOAD = False
    settings.SECURE_PROXY_SSL_HEADER = None
    return settings


@pytest.mark.django_db
def test_localhost_development_is_unchanged(client, settings):
    settings.SECURE_SSL_REDIRECT, settings.SECURE_HSTS_SECONDS, settings.SECURE_PROXY_SSL_HEADER = False, 0, None
    r = client.get(LOGIN)
    assert r.status_code == 200 and "Strict-Transport-Security" not in r.headers


@pytest.mark.django_db
def test_http_is_redirected_and_https_gets_hsts(client, production):
    r = client.get(LOGIN + "?next=/")
    assert r.status_code == 301 and r["Location"] == "https://testserver/accounts/login/?next=/"
    r = client.get(LOGIN, secure=True)
    assert r.status_code == 200 and r.headers["Strict-Transport-Security"] == "max-age=3600"


@pytest.mark.django_db
def test_forwarded_proto_is_ignored_unless_the_proxy_is_trusted(client, production):
    assert client.get(LOGIN, HTTP_X_FORWARDED_PROTO="https").status_code == 301  # a client cannot claim HTTPS
    production.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    from django.test import Client
    trusted = Client()
    assert trusted.get(LOGIN, HTTP_X_FORWARDED_PROTO="https").status_code == 200
    assert trusted.get(LOGIN, HTTP_X_FORWARDED_PROTO="http").status_code == 301
    assert trusted.get(LOGIN).status_code == 301


@pytest.mark.django_db
def test_api_is_redirected_too(client, production):
    assert client.get("/api/dashboard/summary/").status_code == 301
