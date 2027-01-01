"""Society analytics for managers: volume, response times, escalation, peak hours.

Computed in Python over one society's incidents in a time window (a society has
hundreds, not millions), so the same code runs on SQLite, PostgreSQL and Neon.
Times are bucketed in ANALYTICS_TIME_ZONE (India by default) so "peak hours" means
local clock time.
"""
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from .models import Alert, Incident

SEVERITIES = ["critical", "high", "medium", "low", ""]
CATEGORIES = [c for c, _ in Incident.Category.choices]
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))]


def _seconds_stats(values):
    return {"n": len(values),
            "median_s": round(median(values)) if values else None,
            "p90_s": round(_pct(values, 90)) if values else None,
            "mean_s": round(sum(values) / len(values)) if values else None}


def compute(society, weeks=8, now=None):
    now = now or timezone.now()
    tz = ZoneInfo(settings.ANALYTICS_TIME_ZONE)
    start = now - timedelta(weeks=weeks)
    incidents = list(Incident.objects.filter(society=society, created_at__gte=start)
                     .prefetch_related("alerts__recipient"))

    # ---- weekly volume by severity (oldest week first) ----
    week_starts = [(now - timedelta(weeks=weeks - i)) for i in range(weeks)]
    weekly = [{"label": (ws.astimezone(tz)).strftime("%d %b"),
               **{s or "untriaged": 0 for s in SEVERITIES}} for ws in week_starts]
    for inc in incidents:
        idx = min(weeks - 1, int((inc.created_at - start) / timedelta(weeks=1)))
        weekly[idx][inc.severity or "untriaged"] += 1

    # ---- response time = first accept - SOS time ----
    response, response_by_sev, resolve = [], defaultdict(list), []
    responders = Counter()
    for inc in incidents:
        accepted = [a for a in inc.alerts.all()
                    if a.status == Alert.Status.ACCEPTED and a.responded_at]
        if accepted:
            first = min(accepted, key=lambda a: a.responded_at)
            secs = max(0.0, (first.responded_at - inc.created_at).total_seconds())
            response.append(secs)
            response_by_sev[inc.severity or "untriaged"].append(secs)
            if first.recipient_id:
                responders[first.recipient.first_name or first.recipient.username] += 1
        if inc.resolved_at:
            resolve.append(max(0.0, (inc.resolved_at - inc.created_at).total_seconds()))

    # ---- escalation ----
    n = len(incidents)
    escalated = sum(inc.escalation_level >= 2 for inc in incidents)
    level3 = sum(inc.escalation_level >= 3 for inc in incidents)
    human = sum(inc.needs_human_review for inc in incidents)
    answered = len(response)

    # ---- peak hours / days (local time) ----
    hours, days = [0] * 24, [0] * 7
    heat = [[0] * 24 for _ in range(7)]
    for inc in incidents:
        local = inc.created_at.astimezone(tz)
        hours[local.hour] += 1
        days[local.weekday()] += 1
        heat[local.weekday()][local.hour] += 1
    peak_hour = max(range(24), key=lambda h: hours[h]) if n else None

    return {
        "society": society.name,
        "weeks": weeks,
        "time_zone": settings.ANALYTICS_TIME_ZONE,
        "generated_at": now.isoformat(),
        "totals": {
            "incidents": n,
            "critical": sum(i.severity == "critical" for i in incidents),
            "voice": sum(i.is_voice for i in incidents),
            "open": sum(i.status in ("open", "escalated", "active") for i in incidents),
            "answered_rate": answered / n if n else None,
            "escalation_rate": escalated / n if n else None,
            "level3_rate": level3 / n if n else None,
            "human_review": human,
        },
        "weekly": weekly,
        "response": _seconds_stats(response),
        "response_by_severity": {s: _seconds_stats(v) for s, v in response_by_sev.items()},
        "resolve": _seconds_stats(resolve),
        "hours": hours,
        "days": dict(zip(DAYS, days)),
        "heatmap": heat,
        "peak_hour": peak_hour,
        "categories": {c: sum(i.category == c for i in incidents) for c in CATEGORIES},
        "triage_sources": dict(Counter(i.triage_source or "pending" for i in incidents)),
        "top_responders": responders.most_common(5),
    }


def human_duration(seconds):
    if seconds is None:
        return "–"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"
