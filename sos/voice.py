"""Voice SOS: speech-to-text with Whisper (hosted by Groq), then normal triage.

Order matters for safety:
  1. raise_sos() saves the incident and sends every alert at once (no text yet).
  2. Here, in the background: Whisper transcribes the recording.
  3. The transcript becomes the incident's message and is sent to everyone who was
     alerted (Telegram follow-up), then the usual triage agent runs on it.
If transcription fails, the SOS still stands: it is triaged as an empty one-tap SOS
(which the agent treats as at least "high"), and responders see "transcription failed".
The audio is kept in memory only and never written to disk or the database.
"""
import logging
import threading

from django.conf import settings
from django.db import close_old_connections

from config.llm_budget import spend_llm_call

from .models import Incident

logger = logging.getLogger(__name__)

ALLOWED_TYPES = ("audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav",
                 "audio/x-wav", "audio/mp3", "audio/m4a", "audio/x-m4a", "video/webm")


def transcribe(filename, data):
    """Return (text, language). Raises on any failure."""
    if not settings.GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY is not set")
    spend_llm_call("voice")
    from groq import Groq

    client = Groq(api_key=settings.GROQ_API_KEY, timeout=20.0, max_retries=1)
    result = client.audio.transcriptions.create(
        file=(filename or "sos.webm", data), model=settings.GROQ_STT_MODEL,
        response_format="verbose_json", temperature=0,
        # a hint only; Whisper still auto-detects the spoken language
        prompt="Emergency SOS message from a resident in India. Hindi, English or Odia.",
    )
    text = (getattr(result, "text", "") or "").strip()
    return text, (getattr(result, "language", "") or "")


def process_voice_sos(incident_id, filename, data):
    """Transcribe, share the transcript with responders, then triage. Never raises."""
    from triage.service import triage_incident

    try:
        incident = Incident.objects.get(pk=incident_id)
    except Incident.DoesNotExist:
        return
    try:
        text, language = transcribe(filename, data)
        incident.message = text[:2000]
        incident.transcript_language = language[:20]
        incident.transcription_status = (Incident.Transcription.DONE if text
                                         else Incident.Transcription.FAILED)
        logger.warning("VOICE incident #%s transcribed (%s chars, %s)",
                       incident.pk, len(text), language or "?")
    except Exception as exc:
        logger.warning("Voice transcription failed for incident #%s: %s", incident_id, exc)
        incident.transcription_status = Incident.Transcription.FAILED
    incident.save(update_fields=["message", "transcript_language", "transcription_status"])

    if incident.message:
        share_transcript(incident)
    triage_incident(incident.pk)  # same agent, same guardrails as a typed SOS


def share_transcript(incident):
    """Tell everyone who got the first alert what was actually said."""
    from .notify import send_telegram

    chats = {a.recipient.telegram_chat_id for a in
             incident.alerts.select_related("recipient") if a.recipient_id
             and a.recipient.telegram_chat_id}
    for chat in chats:
        send_telegram(chat, f"🎤 Voice SOS #{incident.pk} transcript:\n“{incident.message[:500]}”")


def transcribe_in_background(incident_id, filename, data):
    if not getattr(settings, "SOS_TRIAGE_ASYNC", True):
        process_voice_sos(incident_id, filename, data)
        return

    def worker():
        try:
            process_voice_sos(incident_id, filename, data)
        finally:
            close_old_connections()

    threading.Thread(target=worker, daemon=True).start()
