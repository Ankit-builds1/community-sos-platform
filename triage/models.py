from django.db import models


class TriageTrace(models.Model):
    """One run of the triage agent: which path it took, how long each step took,
    tokens and estimated cost. Powers the observability page; optionally mirrored
    to Langfuse. The SOS text itself is NOT stored here (privacy): only its length."""

    incident = models.ForeignKey("sos.Incident", on_delete=models.CASCADE, null=True,
                                 blank=True, related_name="traces")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    # what the agent decided
    final_source = models.CharField(max_length=10)            # llm / model / rules
    final_category = models.CharField(max_length=20)
    final_severity = models.CharField(max_length=20)
    confidence = models.FloatField(null=True, blank=True)
    injection_suspected = models.BooleanField(default=False)

    # how it got there, e.g. ["llm:error", "student:ok", "guardrail"]
    path = models.JSONField(default=list)
    errors = models.JSONField(default=list)

    # LLM call
    llm_model = models.CharField(max_length=80, blank=True)
    llm_ms = models.PositiveIntegerField(null=True, blank=True)
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    cost_usd = models.FloatField(default=0.0)  # estimate from LLM_PRICES_PER_MTOK

    student_ms = models.PositiveIntegerField(null=True, blank=True)
    total_ms = models.PositiveIntegerField(default=0)
    message_chars = models.PositiveIntegerField(default=0)

    langfuse_trace_id = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def used_fallback(self):
        return self.final_source != "llm"

    def __str__(self):
        return f"Trace #{self.pk} incident {self.incident_id} via {self.final_source}"
