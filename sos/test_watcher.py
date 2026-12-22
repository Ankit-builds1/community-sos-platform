"""Escalations must run without an external scheduler when there is no Celery."""
import time
from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import User

from . import watcher
from .models import Incident
from .services import escalate_incident, raise_sos


class WatcherLoopTests(SimpleTestCase):

    def run_watcher(self, waiting, escalate=None):
        with mock.patch.object(watcher, "escalations_pending", side_effect=waiting), \
             mock.patch.object(watcher, "cleanup_demo_data_task",
                               side_effect=RuntimeError("db down")) as self.cleanup, \
             mock.patch.object(watcher, "run_due_escalations", side_effect=escalate,
                               return_value=0) as run:
            watcher.start(interval=0.01)
            deadline = time.monotonic() + 3
            while watcher.running() and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertFalse(watcher.running())
        return run.call_count

    @override_settings(SOS_INPROCESS_ESCALATION=True)
    def test_runs_until_nothing_is_waiting(self):
        self.assertEqual(self.run_watcher([True, True, False]), 3)
        self.cleanup.assert_called_once_with()  # and its failure did not stop escalations

    @override_settings(SOS_INPROCESS_ESCALATION=True)
    def test_survives_a_database_error(self):
        self.assertEqual(
            self.run_watcher([True, False], escalate=[RuntimeError("db down"), 0, 0]), 3)

    @override_settings(SOS_INPROCESS_ESCALATION=False)
    def test_off_when_celery_does_the_job(self):
        self.assertFalse(watcher.start())


class WatcherWiringTests(TransactionTestCase):

    def test_raising_an_sos_starts_the_watcher(self):
        user = User.objects.create_user("ravi", password="pass12345!")
        with mock.patch("sos.watcher.start") as start, \
             mock.patch("triage.service.triage_in_background"):
            raise_sos(user, message="help")
        start.assert_called_once_with()

    def test_two_schedulers_cannot_skip_a_level(self):
        """Cron and the watcher may pick up the same incident at the same moment."""
        user = User.objects.create_user("ravi", password="pass12345!")
        incident = Incident.objects.create(resident=user)
        Incident.objects.filter(pk=incident.pk).update(
            last_escalated_at=timezone.now() - timedelta(hours=1))
        self.assertTrue(escalate_incident(incident))
        self.assertFalse(escalate_incident(incident))  # second scheduler, stale copy
        incident.refresh_from_db()
        self.assertEqual(incident.escalation_level, 2)
