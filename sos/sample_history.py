"""8 weeks of made-up, clearly labelled incidents for a new sandbox, so its analytics
page has something to show. Marked is_sample=True: hidden from the live board and
never alerting anyone. Patterns are plausible, not real data: more incidents in the
evening and early morning, critical ones answered fastest, a few escalations."""
import random
from datetime import timedelta

from django.utils import timezone

from .models import Alert, Incident

MESSAGES = {
    ("medical", "critical"): ["Papa ko chhati mein dard hai, pasina aa raha hai",
                              "Mom collapsed in the kitchen, not responding"],
    ("medical", "high"): ["Dadi ki sugar bahut low lag rahi hai", "Wife fainted, now awake but very weak"],
    ("medical", "medium"): ["High fever since morning, need a doctor"],
    ("fall", "high"): ["Nana bathroom mein gir gaye, uth nahi pa rahe"],
    ("fall", "critical"): ["Fell on the stairs and hit his head, bleeding"],
    ("fire", "critical"): ["Kitchen mein aag lag gayi", "Smell of gas in the flat"],
    ("security", "critical"): ["Someone is breaking the lock of my door"],
    ("security", "high"): ["Stranger following me near tower B"],
    ("other", "high"): ["Stuck in the lift between floors"],
    ("other", "low"): ["Pressed by mistake, sorry"],
}
WEIGHTS = {("medical", "critical"): 7, ("medical", "high"): 6, ("medical", "medium"): 3,
           ("fall", "high"): 5, ("fall", "critical"): 2, ("fire", "critical"): 3,
           ("security", "critical"): 2, ("security", "high"): 3, ("other", "high"): 3,
           ("other", "low"): 3}
# local-hour weights: quiet at night, peaks early morning and evening
HOUR_WEIGHTS = [1, 0, 0, 0, 1, 1, 3, 6, 5, 2, 2, 2, 2, 2, 2, 2, 3, 5, 9, 12, 10, 6, 3, 1]
DEFAULT_N = 60
ANSWER_SECONDS = {"critical": (25, 140), "high": (45, 260), "medium": (90, 600),
                  "low": (120, 900)}


def seed(society, resident, responders, flat=None, n=DEFAULT_N, seed_value=None, now=None):
    """Create n sample incidents over the last 8 weeks. Returns how many were made."""
    rng = random.Random(seed_value)
    now = now or timezone.now()
    kinds, kind_w = zip(*WEIGHTS.items())
    made = 0
    for _ in range(n):
        category, severity = rng.choices(kinds, kind_w)[0]
        day = rng.randint(1, 55)
        hour = rng.choices(range(24), HOUR_WEIGHTS)[0]
        # HOUR_WEIGHTS are India local hours; UTC = IST - 5:30
        created = (now - timedelta(days=day)).replace(hour=0, minute=0, second=0) \
            + timedelta(hours=hour, minutes=rng.randint(0, 59)) - timedelta(hours=5, minutes=30)
        escalation = rng.choices([1, 2, 3], [78, 17, 5])[0]
        answered = escalation < 3 or rng.random() < 0.5
        lo, hi = ANSWER_SECONDS[severity]
        wait = rng.uniform(lo, hi) * (1 + 0.8 * (escalation - 1))

        inc = Incident.objects.create(
            resident=resident, society=society, flat=flat, category=category,
            severity=severity, message=rng.choice(MESSAGES[(category, severity)]),
            status=Incident.Status.RESOLVED if answered else Incident.Status.CLOSED,
            escalation_level=escalation, needs_human_review=not answered,
            triage_source=rng.choices(["llm", "model", "rules"], [85, 12, 3])[0],
            triage_confidence=round(rng.uniform(0.7, 0.99), 2),
            is_voice=rng.random() < 0.15, is_sample=True,
        )
        responder = rng.choice(responders) if answered else None
        if responder:
            Alert.objects.create(incident=inc, recipient=responder,
                                 audience=Alert.Audience.VOLUNTEER,
                                 status=Alert.Status.ACCEPTED,
                                 responded_at=created + timedelta(seconds=wait))
        Incident.objects.filter(pk=inc.pk).update(
            created_at=created, last_escalated_at=created,
            assigned_responder=responder,
            resolved_at=created + timedelta(seconds=wait + rng.uniform(300, 2400))
            if answered else None)
        made += 1
    return made
