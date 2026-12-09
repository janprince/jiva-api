"""A stand-in for Arkesel at the HTTP layer, so ArkeselBackend's own request
building and answer reading run in tests. Use the `arkesel` fixture."""

import pytest

from apps.messaging import arkesel as arkesel_module


class FakeArkesel:
    def __init__(self):
        self.calls = []
        self.mode = "ok"  # ok | refused | unauthorized | down
        self._ids = iter(range(1, 10**9))

    def request(self, url, *, api_key, body, timeout):
        call = {"url": url, "api_key": api_key, "body": body, "timeout": timeout, "accepted": False}
        self.calls.append(call)
        if self.mode == "down":
            raise arkesel_module.ArkeselError("Could not reach Arkesel: timed out")
        if self.mode == "unauthorized":
            raise arkesel_module.ArkeselError("Invalid API key", 401)
        if self.mode == "refused":
            return {"status": "error", "message": "Insufficient balance"}
        call["accepted"] = True
        return {"status": "success",
                "data": [{"recipient": r, "id": f"ark-{next(self._ids)}"} for r in body["recipients"]]}

    @property
    def sent(self):
        """(number, message) for every number Arkesel accepted."""
        return [("+" + r, c["body"]["message"]) for c in self.calls if c["accepted"] for r in c["body"]["recipients"]]


@pytest.fixture
def arkesel(monkeypatch, settings):
    fake = FakeArkesel()
    monkeypatch.setattr(arkesel_module, "request", fake.request)
    settings.SMS_BACKEND = "apps.messaging.sms.ArkeselBackend"
    settings.ARKESEL_API_KEY = "test-key"
    settings.ARKESEL_SENDER_ID = "JCF"
    return fake
