"""Sends queued bulk SMS from inside the web process, in one background thread.

The staff API calls `start()` after a send or a retry; `config/wsgi.py` calls
`resume()` when the server starts, to carry on with anything a restart cut
short. The thread ends when nothing is waiting. The rules on what may be sent,
and never sent twice, are in `services`, so several processes can do this at once.
"""

import logging
import threading

from django.conf import settings
from django.db import connection

from . import services

log = logging.getLogger(__name__)

RETRY_SECONDS = 30

_lock = threading.Lock()
_wake = threading.Event()
_thread: threading.Thread | None = None


def start() -> None:
    """Send what is waiting, without making the caller wait."""
    global _thread
    with _lock:
        _wake.set()
        if _thread is None:
            _thread = threading.Thread(target=_run, name="sms-sender", daemon=True)
            _thread.start()


def resume() -> None:
    """On server start. Not in development, where the database may be shared."""
    if not settings.DEBUG:
        log.info("Bulk SMS goes through %s.", settings.SMS_BACKEND)
        start()


def send_waiting() -> bool:
    """One pass over the queue. True when something is still unfinished: numbers
    another process holds, or that a crash left behind (swept after a while)."""
    swept = services.sweep_stuck()
    if swept:
        log.warning("%d number(s) were interrupted while sending; marked failed.", swept)
    for broadcast in list(services.waiting_broadcasts()):
        try:
            sent = services.send_broadcast(broadcast.pk)
        except Exception:  # one bad send must not hold up the others
            log.exception("SMS broadcast %s was interrupted", broadcast.pk)
        else:
            if sent:
                log.info("SMS broadcast %s: %d sent.", broadcast.pk, sent)
    return services.waiting_broadcasts().exists()


def _run() -> None:
    global _thread
    while True:
        _wake.clear()
        try:
            unfinished = send_waiting()
        except Exception:  # e.g. the database is away; the queue is safe there
            log.exception("Bulk SMS could not be checked; trying again in %d seconds", RETRY_SECONDS)
            unfinished = True
        finally:
            connection.close()
        if unfinished:
            _wake.wait(RETRY_SECONDS)
            continue
        with _lock:
            if not _wake.is_set():  # else a send was queued meanwhile
                _thread = None
                return
