"""Fine-tuned triage model ("student"), distilled from the LLM teacher.

Runs locally with onnxruntime, loaded in low memory (see config/local_models.py):
no API, no GPU, about 20-50 ms per message. Used when the LLM is unavailable,
rate-limited, over budget or unsure, instead of falling straight to keyword rules.

Model files (from triage/finetune/train.py) live in triage/finetune/model/:
    model.onnx  tokenizer.json  config.json
If they are missing, available() returns False and the agent skips this step.
"""
import json
import logging
import threading
from pathlib import Path

import numpy as np
from django.conf import settings

from config import local_models

from .schema import TriageResult

logger = logging.getLogger(__name__)
MODEL_DIR = Path(__file__).resolve().parent / "finetune" / "model"
_lock = threading.Lock()
_loaded = None  # (session, config) once loaded


def available():
    return (getattr(settings, "TRIAGE_STUDENT_ENABLED", True)
            and (MODEL_DIR / "model.onnx").exists())


def _load():
    """Lazy, thread-safe: the model is only loaded the first time it is needed."""
    global _loaded
    if _loaded is None:
        with _lock:
            if _loaded is None:
                config = json.loads((MODEL_DIR / "config.json").read_text())
                mapped = MODEL_DIR / "model.mapped.onnx"  # written by `triage_model pull`
                if not mapped.exists():
                    local_models.make_mappable(MODEL_DIR / "model.onnx", mapped)
                _loaded = (local_models.open_session(mapped), config)
    return _loaded


def _softmax(x):
    e = np.exp(x - x.max())
    return e / e.sum()


def safe_severity(probs, tau):
    """Most serious level whose cumulative probability P(sev >= level) reaches tau
    (same decision rule the model was tuned with)."""
    cum = np.cumsum(probs[::-1])[::-1]
    for k in range(len(probs) - 1, -1, -1):
        if cum[k] >= tau:
            return k
    return int(np.argmax(probs))


SUMMARY = {
    "medical": "A medical emergency was reported",
    "fall": "A fall was reported",
    "fire": "A fire or gas emergency was reported",
    "security": "A security emergency was reported",
    "other": "An emergency was reported",
}


def predict(message: str) -> TriageResult:
    session, config = _load()
    cat_logits, sev_logits = local_models.run(session, message or "help")
    cat_p, sev_p = _softmax(cat_logits[0]), _softmax(sev_logits[0])

    category = config["categories"][int(cat_p.argmax())]
    severity = config["severities"][safe_severity(sev_p, config.get("tau", 0.35))]
    confidence = float(min(cat_p.max(), sev_p.max()))
    return TriageResult(
        category=category, severity=severity, confidence=round(confidence, 3),
        guardian_summary=f"{SUMMARY[category]} ({severity} priority). Responders have been alerted.",
        source="model", model="fine-tuned " + config.get("base", "").split("/")[-1],
    )
