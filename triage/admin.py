from django.contrib import admin

from .models import TriageTrace


@admin.register(TriageTrace)
class TriageTraceAdmin(admin.ModelAdmin):
    list_display = ("id", "created_at", "incident", "final_source", "final_severity",
                    "llm_model", "llm_ms", "total_ms", "prompt_tokens", "completion_tokens")
    list_filter = ("final_source", "final_severity", "llm_model")
    readonly_fields = [f.name for f in TriageTrace._meta.fields]
