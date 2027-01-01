"""Tests for voice SOS, manager analytics and LLM observability (all offline:
the LLM, Whisper and Langfuse are mocked)."""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import User
from community import services as community
from sos import analytics
from sos.models import Alert, Incident
from sos.sample_history import DEFAULT_N as N
from sos.tasks import cleanup_demo_data_task
from triage import tracing
from triage.models import TriageTrace
from triage.schema import TriageResult

LLM_DOWN = mock.patch("triage.graph.llm_triage", side_effect=RuntimeError("groq down"))


def llm_ok(**kw):
    return TriageResult(category="medical", severity="critical", confidence=0.95,
                        guardian_summary="Chest pain reported.", source="llm",
                        model="openai/gpt-oss-120b", prompt_tokens=800,
                        completion_tokens=60, **kw)


def sandbox():
    ids = community.create_sandbox()
    return {k: User.objects.get(id=v) for k, v in ids.items()}


@override_settings(SOS_TRIAGE_ASYNC=False, SOS_USE_CELERY=False)
class ObservabilityTests(TestCase):

    def setUp(self):
        self.u = sandbox()

    def raise_(self, message="Papa ko chhati mein dard"):
        from sos.services import raise_sos
        with self.captureOnCommitCallbacks(execute=True):
            return raise_sos(self.u["resident"], message=message)

    @mock.patch("triage.graph.llm_triage", return_value=llm_ok())
    def test_llm_run_is_traced_with_tokens_and_cost(self, _):
        inc = self.raise_()
        t = TriageTrace.objects.get(incident=inc)
        self.assertEqual(t.path, ["llm:ok", "guardrail"])
        self.assertEqual((t.prompt_tokens, t.completion_tokens), (800, 60))
        self.assertAlmostEqual(t.cost_usd, (800 * 0.15 + 60 * 0.60) / 1e6)
        self.assertEqual(t.message_chars, len(inc.message))

    @LLM_DOWN
    def test_fallback_path_and_error_are_recorded(self, _):
        t = TriageTrace.objects.get(incident=self.raise_("help"))
        self.assertEqual(t.path[0], "llm:error")
        self.assertEqual(t.final_source, "rules")
        self.assertTrue(any("groq down" in e for e in t.errors))
        self.assertTrue(t.used_fallback)

    def test_trace_failure_never_breaks_triage(self):
        with mock.patch("triage.graph.llm_triage", return_value=llm_ok()), \
             mock.patch("triage.models.TriageTrace.objects.create", side_effect=Exception("db")):
            inc = self.raise_()
        inc.refresh_from_db()
        self.assertEqual(inc.severity, "critical")  # triage result still saved

    @override_settings(LANGFUSE_PUBLIC_KEY="pk", LANGFUSE_SECRET_KEY="sk")
    @mock.patch("triage.graph.llm_triage", return_value=llm_ok())
    @mock.patch("triage.tracing.threading.Thread")
    def test_langfuse_export_keeps_sos_text_private(self, thread, _):
        inc = self.raise_("secret details about my father")
        trace = thread.call_args.kwargs["args"][0]
        self.assertEqual(thread.call_args.kwargs["args"][1], None)  # no text by default
        batch = tracing.build_langfuse_batch(trace)["batch"]
        types = [e["type"] for e in batch]
        self.assertEqual(types[:2], ["trace-create", "generation-create"])
        self.assertNotIn("secret", json.dumps(batch))
        self.assertEqual(batch[1]["body"]["usage"]["input"], 800)
        self.assertEqual(batch[0]["body"]["input"], {"message_chars": len(inc.message)})

    def test_ops_page_for_manager_only(self):
        self.client.force_login(self.u["resident"])
        self.assertEqual(self.client.get("/ops/").status_code, 302)
        with mock.patch("triage.graph.llm_triage", return_value=llm_ok()):
            self.raise_()
        self.client.force_login(self.u["manager"])
        page = self.client.get("/ops/")
        self.assertContains(page, "llm:ok")
        self.assertContains(page, "Triage runs")


@override_settings(SOS_TRIAGE_ASYNC=False, SOS_USE_CELERY=False, GROQ_API_KEY="test")
class VoiceSOSTests(TestCase):

    def setUp(self):
        self.u = sandbox()
        self.client.force_login(self.u["resident"])

    def post(self, data=b"fake-webm-bytes", ctype="audio/webm", **extra):
        audio = SimpleUploadedFile("sos.webm", data, content_type=ctype)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post("/api/incidents/voice/", {"audio": audio, **extra})

    @LLM_DOWN
    @mock.patch("sos.voice.transcribe", return_value=("Mummy behosh ho gayi hai", "hindi"))
    def test_voice_sos_alerts_first_then_transcribes_and_triages(self, stt, _):
        res = self.post(category="medical")
        self.assertEqual(res.status_code, 201)
        inc = Incident.objects.get(pk=res.json()["id"])
        self.assertTrue(inc.is_voice)
        self.assertEqual(inc.transcription_status, "done")
        self.assertEqual(inc.message, "Mummy behosh ho gayi hai")
        self.assertEqual(inc.transcript_language, "hindi")
        self.assertTrue(inc.alerts.exists())               # alerts went out
        self.assertEqual(stt.call_args.args[1], b"fake-webm-bytes")
        self.assertTrue(inc.triaged_at)                    # triage ran on the transcript
        self.assertTrue(TriageTrace.objects.filter(incident=inc).exists())

    @LLM_DOWN
    @mock.patch("sos.voice.transcribe", side_effect=RuntimeError("whisper down"))
    def test_failed_transcription_still_keeps_the_sos(self, *_):
        res = self.post()
        inc = Incident.objects.get(pk=res.json()["id"])
        self.assertEqual(inc.transcription_status, "failed")
        self.assertEqual(inc.message, "")
        self.assertIn(inc.severity, ("high", "critical"))  # empty SOS is at least high
        self.assertTrue(inc.alerts.exists())

    @mock.patch("sos.voice.transcribe")
    def test_transcript_is_sent_to_linked_responders(self, stt):
        stt.return_value = ("Aag lag gayi", "hindi")
        User.objects.filter(pk=self.u["security"].pk).update(telegram_chat_id="777")
        with mock.patch("sos.notify.send_telegram") as tg, LLM_DOWN:
            self.post()
        texts = [c.args[1] for c in tg.call_args_list]
        self.assertTrue(any("transcript" in t and "Aag lag gayi" in t for t in texts))

    def test_rejects_missing_oversized_or_wrong_files(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post("/api/incidents/voice/", {}).status_code, 400)
        with override_settings(VOICE_MAX_BYTES=10):
            self.assertEqual(self.post(b"x" * 11).status_code, 400)
        self.assertEqual(self.post(ctype="application/pdf").status_code, 400)
        # (the sandbox's sample history has voice incidents too: ignore those)
        self.assertFalse(Incident.objects.filter(is_voice=True, is_sample=False).exists())

    @mock.patch("groq.Groq")
    def test_transcribe_calls_whisper(self, groq):
        from sos.voice import transcribe
        groq.return_value.audio.transcriptions.create.return_value = SimpleNamespace(
            text=" Help me ", language="english")
        self.assertEqual(transcribe("a.webm", b"1"), ("Help me", "english"))
        kwargs = groq.return_value.audio.transcriptions.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "whisper-large-v3-turbo")


class AnalyticsTests(TestCase):

    def setUp(self):
        self.u = sandbox()
        self.society = self.u["manager"].residency.society

    def test_sandbox_gets_sample_history_hidden_from_board(self):
        self.assertEqual(Incident.objects.filter(society=self.society, is_sample=True).count(), N)
        self.client.force_login(self.u["security"])
        self.assertEqual(self.client.get("/api/incidents/").json(), [])

    def test_compute_numbers_are_consistent(self):
        d = analytics.compute(self.society)
        self.assertEqual(d["totals"]["incidents"], N)
        self.assertEqual(sum(sum(w[k] for k in w if k != "label") for w in d["weekly"]), N)
        self.assertEqual(sum(d["hours"]), N)
        self.assertEqual(sum(map(sum, d["heatmap"])), N)
        self.assertEqual(sum(d["categories"].values()), N)
        self.assertGreater(d["response"]["n"], 0)
        self.assertLessEqual(d["response"]["median_s"], d["response"]["p90_s"])

    def test_response_time_is_first_accept(self):
        other = community.create_sandbox()  # a clean society with a known incident
        mgr = User.objects.get(id=other["manager"])
        soc = mgr.residency.society
        Incident.objects.filter(society=soc).delete()
        now = timezone.now()
        inc = Incident.objects.create(resident=User.objects.get(id=other["resident"]),
                                      society=soc, severity="critical")
        Incident.objects.filter(pk=inc.pk).update(created_at=now - timedelta(minutes=10))
        for secs in (90, 40):
            Alert.objects.create(incident=inc, audience="volunteer", status="accepted",
                                 responded_at=now - timedelta(minutes=10) + timedelta(seconds=secs))
        d = analytics.compute(soc, now=now)
        self.assertEqual(d["response"]["median_s"], 40)
        self.assertEqual(d["response_by_severity"]["critical"]["n"], 1)

    def test_pages_and_permissions(self):
        self.client.force_login(self.u["resident"])
        self.assertEqual(self.client.get("/api/analytics/").status_code, 403)
        self.assertEqual(self.client.get("/manage/analytics/").status_code, 302)
        self.client.force_login(self.u["manager"])
        self.assertContains(self.client.get("/manage/analytics/"), "sample history")
        data = self.client.get("/api/analytics/?weeks=4").json()
        self.assertEqual(data["weeks"], 4)

    @override_settings(DEMO_MODE=True, DEMO_RETENTION_HOURS=24)
    def test_demo_cleanup_keeps_sample_history(self):
        cleanup_demo_data_task()
        self.assertEqual(Incident.objects.filter(is_sample=True).count(), N)
