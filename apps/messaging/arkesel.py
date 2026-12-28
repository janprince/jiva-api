"""The HTTP call to Arkesel, kept in one function so tests can replace it
(apps/messaging/tests/fakes.py) and no test ever reaches Arkesel."""

import json
import urllib.error
import urllib.request


class ArkeselError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def request(url: str, *, api_key: str, body: dict, timeout: float) -> dict:
    """POST JSON to Arkesel and return its JSON answer."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "api-key": api_key, "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": "jiva-api/1.0"})  # Arkesel's firewall answers 403 to Python's own name
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec: fixed https URL from settings
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            answer = json.loads(exc.read() or b"{}")
        except ValueError:
            answer = {}
        raise ArkeselError(answer.get("message") or f"Arkesel answered {exc.code}", exc.code) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ArkeselError(f"Could not reach Arkesel: {exc}") from exc
