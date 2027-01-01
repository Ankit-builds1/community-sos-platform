"""One-off end-to-end check against the REAL Groq API (run with manage.py shell).
Creates a sandbox (auto-deleted after 24 h), sends a real voice SOS, and renders the
analytics and ops pages. Not part of the test suite."""
import os
import time

from django.test import Client, override_settings

from accounts.models import User
from community.services import create_sandbox
from sos import analytics
from sos.models import Incident
from triage.models import TriageTrace

with override_settings(SOS_TRIAGE_ASYNC=False, ALLOWED_HOSTS=["*"]):
    ids = create_sandbox()
    resident, manager = User.objects.get(id=ids["resident"]), User.objects.get(id=ids["manager"])
    c = Client()
    c.force_login(resident)
    wav = open(os.path.join(os.environ["TEMP"], "sos_test.wav"), "rb")
    t0 = time.perf_counter()
    r = c.post("/api/incidents/voice/", {"audio": wav})
    print("E2E voice POST:", r.status_code, f"{(time.perf_counter() - t0):.1f}s total")
    inc = Incident.objects.get(pk=r.json()["id"])
    print("E2E alerts sent:", inc.alerts.count())
    print("E2E transcription:", inc.transcription_status, "|", inc.transcript_language, "|", inc.message)
    print("E2E triage:", inc.category, inc.severity, inc.triage_source, inc.triage_confidence)
    t = TriageTrace.objects.get(incident=inc)
    print("E2E trace:", t.path, t.llm_model, f"{t.llm_ms}ms", t.prompt_tokens, t.completion_tokens,
          f"${t.cost_usd:.6f}")
    d = analytics.compute(manager.residency.society)
    print("E2E analytics:", d["totals"]["incidents"], "incidents, median response",
          analytics.human_duration(d["response"]["median_s"]), "peak hour", d["peak_hour"])
    c.force_login(manager)
    for url in ("/manage/analytics/", "/api/analytics/", "/ops/", "/board/"):
        print("E2E page", url, c.get(url).status_code)
