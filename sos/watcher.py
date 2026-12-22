"""Runs escalations inside the web process when there is no Celery (e.g. Render free).

One background thread checks every 10 s, only while an SOS is still unanswered, then
stops, so an idle app makes no database calls. It also starts once with the server to
pick up any SOS that was waiting when the previous process stopped. Each time it starts
it also deletes expired sandboxes.
"""
import logging
import threading

from django.conf import settings
from django.db import close_old_connections, connection

from .models import Incident
from .services import run_due_escalations
from .tasks import cleanup_demo_data_task

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = 10

_lock = threading.Lock()
_thread = None
_requested = False  # an SOS arrived; do not stop before checking again


def running():
    return _thread is not None


def escalations_pending():
    return Incident.objects.filter(
        status__in=[Incident.Status.OPEN, Incident.Status.ESCALATED],
        needs_human_review=False).exists()


def start(interval=INTERVAL_SECONDS):
    """Make sure the watcher is running. Returns False when Celery does this job."""
    global _thread, _requested
    if not settings.SOS_INPROCESS_ESCALATION:
        return False
    with _lock:
        _requested = True
        if _thread is None:
            _thread = threading.Thread(target=_loop, args=(interval,), daemon=True,
                                       name="sos-escalations")
            _thread.start()
    return True


def _loop(interval):
    global _thread, _requested
    pause = threading.Event()
    try:
        cleanup_demo_data_task()
    except Exception:  # clean-up must never stop escalations
        logger.exception("Sandbox clean-up failed")
    while True:
        with _lock:
            _requested = False
        try:
            close_old_connections()
            run_due_escalations()
            pending = escalations_pending()
        except Exception:  # e.g. database briefly unreachable: keep trying
            logger.exception("Escalation check failed, retrying")
            pending = True
        with _lock:
            if not pending and not _requested:
                _thread = None
                break
        pause.wait(interval)
    connection.close()
