import io

from apps.payments import providers


def test_requests_do_not_use_pythons_default_name(monkeypatch):
    """Paystack's firewall refuses "Python-urllib", which stops every payment."""
    sent = []

    def urlopen(req, timeout):
        sent.append(req)
        return io.BytesIO(b"{}")

    monkeypatch.setattr(providers.urllib.request, "urlopen", urlopen)
    providers.request("GET", "https://api.example.test/", headers={"Authorization": "Bearer x"})

    assert sent[0].get_header("User-agent") == providers.USER_AGENT
    assert sent[0].get_header("Authorization") == "Bearer x"
