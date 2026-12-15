"""Tokens can be signed with a real key, as on staging and production."""

import os
import subprocess
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings


def test_a_configured_key_signs_tokens_in_a_fresh_process():
    # A fresh interpreter, configured like production, so nothing imported
    # by the test run (or by the development key) can hide a missing import.
    # Loading `hashes` first is what serving a request does before the first
    # token is signed: allauth's lazy `cryptography` then resolves to the real
    # `primitives` package, which has no `serialization` unless imported.
    pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_DEBUG": "false",
        "JWT_EPHEMERAL_KEY": "false",
        "JWT_PRIVATE_KEY": pem,
    }
    script = (
        "import django; django.setup();"
        "import cryptography.hazmat.primitives.hashes;"
        "from allauth.core.internal import jwkkit;"
        "from django.conf import settings;"
        "jwkkit.load_jwk_from_pem(settings.HEADLESS_JWT_PRIVATE_KEY);"
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
