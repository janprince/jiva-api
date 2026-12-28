"""The real request to Arkesel, stopped just before the network."""

import importlib.util
import io

from apps.messaging import arkesel


def test_requests_name_their_sender(monkeypatch):
    # A fresh copy: conftest replaces `arkesel.request` in every test.
    spec = importlib.util.spec_from_file_location("arkesel_real", arkesel.__file__)
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)
    seen = []

    def urlopen(req, timeout):
        seen.append(req)
        return io.BytesIO(b'{"status": "success"}')

    monkeypatch.setattr(real.urllib.request, "urlopen", urlopen)
    assert real.request("https://sms.example", api_key="k", body={}, timeout=1) == {"status": "success"}
    assert seen[0].get_header("User-agent") == "jiva-api/1.0" and seen[0].get_header("Api-key") == "k"
