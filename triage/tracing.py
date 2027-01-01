"""Observability for the triage agent.

Every triage run is saved as a TriageTrace (path taken, latency, tokens, estimated
cost, errors) and shown on the /ops/ page. If LANGFUSE_PUBLIC_KEY and
LANGFUSE_SECRET_KEY are set, the same trace is also sent to Langfuse through its
public ingestion API, in a background thread.

Privacy: the SOS text is never stored in a trace and is sent to Langfuse only when
LANGFUSE_SEND_MESSAGES=1 (default off); otherwise only its length goes out.
Tracing can never break triage: every function here swallows its own errors.
"""
import base64
import json
import logging
import threading
import urllib.request
import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)


def estimate_cost(model, prompt_tokens, completion_tokens):
    """USD estimate from LLM_PRICES_PER_MTOK = {model: (input, output) per 1M tokens}."""
    price_in, price_out = settings.LLM_PRICES_PER_MTOK.get(model, (0.0, 0.0))
    return (prompt_tokens * price_in + completion_tokens * price_out) / 1_000_000


def describe_path(state):
    """Turn the graph state into a readable path such as ["llm:error", "student:ok"]."""
    final = state["final"]
    errors = state.get("errors", [])
    latency = state.get("latency_ms", {})
    call = state.get("llm_call")
    path = []

    if any(e.startswith("llm:") for e in errors):
        path.append("llm:error")
    elif call:
        path.append("llm:ok" if final.source == "llm" else "llm:unsure")

    if path and path[0] != "llm:ok":
        if any(e.startswith("student:") for e in errors):
            path.append("student:error")
        elif "student" in latency:
            path.append("student:ok" if final.source == "model" else "student:unsure")
        else:
            path.append("student:unavailable")

    path.append("guardrail" if final.source in ("llm", "model") else "rules")
    return path


def record(incident, state, total_ms):
    """Save a TriageTrace for this run; returns it, or None if anything failed."""
    try:
        from .models import TriageTrace

        final = state["final"]
        call = state.get("llm_call") or {}
        latency = state.get("latency_ms", {})
        model = call.get("model", "")
        p_tok, c_tok = call.get("prompt_tokens", 0), call.get("completion_tokens", 0)
        trace = TriageTrace.objects.create(
            incident=incident,
            final_source=final.source, final_category=final.category,
            final_severity=final.severity, confidence=final.confidence,
            injection_suspected=final.injection_suspected,
            path=describe_path(state),
            errors=[e[:300] for e in state.get("errors", [])],
            llm_model=model, llm_ms=latency.get("llm"),
            prompt_tokens=p_tok, completion_tokens=c_tok,
            cost_usd=estimate_cost(model, p_tok, c_tok),
            student_ms=latency.get("student"), total_ms=int(total_ms),
            message_chars=len(incident.message or "") if incident else 0,
        )
        if langfuse_enabled():
            trace.langfuse_trace_id = uuid.uuid4().hex
            trace.save(update_fields=["langfuse_trace_id"])
            text = incident.message if (incident and settings.LANGFUSE_SEND_MESSAGES) else None
            threading.Thread(target=send_to_langfuse, args=(trace, text), daemon=True).start()
        return trace
    except Exception:
        logger.exception("Could not record triage trace (triage itself is unaffected)")
        return None


# ---------------- Langfuse ----------------

def langfuse_enabled():
    return bool(settings.LANGFUSE_PUBLIC_KEY and settings.LANGFUSE_SECRET_KEY)


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def build_langfuse_batch(trace, message_text=None):
    """Langfuse ingestion events: one trace, one generation for the LLM call,
    one span for the fine-tuned model if it ran."""
    end = trace.created_at
    start = end - timedelta(milliseconds=trace.total_ms)
    tid = trace.langfuse_trace_id
    output = {"category": trace.final_category, "severity": trace.final_severity,
              "source": trace.final_source, "confidence": trace.confidence}
    events = [{
        "id": uuid.uuid4().hex, "timestamp": _iso(end), "type": "trace-create",
        "body": {
            "id": tid, "name": "sos-triage", "timestamp": _iso(start),
            "input": message_text if message_text is not None
                     else {"message_chars": trace.message_chars},
            "output": output,
            "metadata": {"incident_id": trace.incident_id, "path": trace.path,
                         "errors": trace.errors, "total_ms": trace.total_ms,
                         "injection_suspected": trace.injection_suspected},
            "tags": ["triage", f"source:{trace.final_source}",
                    f"severity:{trace.final_severity}"]
                    + (["fallback"] if trace.used_fallback else []),
        },
    }]
    if trace.llm_model or trace.llm_ms is not None:
        llm_end = start + timedelta(milliseconds=trace.llm_ms or 0)
        events.append({
            "id": uuid.uuid4().hex, "timestamp": _iso(llm_end), "type": "generation-create",
            "body": {
                "id": uuid.uuid4().hex, "traceId": tid, "name": "llm-classify",
                "model": trace.llm_model or "unknown", "startTime": _iso(start),
                "endTime": _iso(llm_end),
                "usage": {"input": trace.prompt_tokens, "output": trace.completion_tokens,
                          "unit": "TOKENS"},
                "level": "ERROR" if "llm:error" in trace.path else "DEFAULT",
                "statusMessage": next((e for e in trace.errors if e.startswith("llm:")), None),
                "metadata": {"estimated_cost_usd": trace.cost_usd},
            },
        })
    if trace.student_ms is not None:
        s_start = start + timedelta(milliseconds=trace.llm_ms or 0)
        events.append({
            "id": uuid.uuid4().hex, "timestamp": _iso(end), "type": "span-create",
            "body": {"id": uuid.uuid4().hex, "traceId": tid, "name": "fine-tuned-model",
                     "startTime": _iso(s_start),
                     "endTime": _iso(s_start + timedelta(milliseconds=trace.student_ms))},
        })
    return {"batch": events}


def send_to_langfuse(trace, message_text=None):
    try:
        payload = json.dumps(build_langfuse_batch(trace, message_text)).encode()
        auth = base64.b64encode(
            f"{settings.LANGFUSE_PUBLIC_KEY}:{settings.LANGFUSE_SECRET_KEY}".encode()).decode()
        req = urllib.request.Request(
            settings.LANGFUSE_HOST.rstrip("/") + "/api/public/ingestion", data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Basic {auth}"})
        with urllib.request.urlopen(req, timeout=8) as res:
            if res.status >= 300:
                logger.warning("Langfuse ingestion returned %s", res.status)
    except Exception as exc:
        logger.warning("Langfuse export failed (trace kept locally): %s", exc)


# ---------------- Summary for the /ops/ page ----------------

def _pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))]


def summarise(traces):
    traces = list(traces)
    n = len(traces)
    by_source = {s: sum(t.final_source == s for t in traces) for s in ("llm", "model", "rules")}
    llm_ms = [t.llm_ms for t in traces if t.llm_ms is not None and "llm:error" not in t.path]
    student_ms = [t.student_ms for t in traces if t.student_ms is not None]
    errors = [t for t in traces if t.errors]
    return {
        "n": n,
        "by_source": by_source,
        "fallback_rate": (by_source["model"] + by_source["rules"]) / n if n else None,
        "llm_error_rate": sum("llm:error" in t.path for t in traces) / n if n else None,
        "llm_p50_ms": _pct(llm_ms, 50), "llm_p95_ms": _pct(llm_ms, 95),
        "student_p50_ms": _pct(student_ms, 50),
        "total_p95_ms": _pct([t.total_ms for t in traces], 95),
        "prompt_tokens": sum(t.prompt_tokens for t in traces),
        "completion_tokens": sum(t.completion_tokens for t in traces),
        "cost_usd": sum(t.cost_usd for t in traces),
        "injections": sum(t.injection_suspected for t in traces),
        "recent_errors": errors[:8],
    }


def window(days=7):
    from .models import TriageTrace
    return TriageTrace.objects.filter(created_at__gte=timezone.now() - timedelta(days=days))
