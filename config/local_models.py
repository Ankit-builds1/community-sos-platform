"""Low-memory loading for the two local ONNX models (first-aid search and offline triage).

The free host has 512 MB of RAM. The Hugging Face tokenizer needs ~300 MB for this
250k-word vocabulary and a normal ONNX load copies all weights, so one request could
get the whole server killed. Instead:
- SentencePiece reads the original vocabulary file and gives the same token ids.
- Weights live in a separate .data file that ONNX Runtime memory-maps, so the large
  embedding table is paged in from disk only where it is used.
"""
import os
import threading
from pathlib import Path

import numpy as np
from django.conf import settings

REPO = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
VOCAB_FILE = "sentencepiece.bpe.model"
EMBEDDER_FILE = "onnx/model_quint8_avx2.onnx"
MAX_TOKENS = 128

_lock = threading.RLock()
_vocab = None
_embedder = None


def models_dir() -> Path:
    # Same variable as before, so existing Docker and CI settings keep working
    return Path(os.getenv("FASTEMBED_CACHE_PATH") or settings.BASE_DIR / ".models") / "minilm-int8"


def _download(name) -> Path:
    path = models_dir() / name
    if not path.exists():
        from huggingface_hub import hf_hub_download
        hf_hub_download(REPO, name, revision=REVISION, local_dir=models_dir())
    return path


def make_mappable(source: Path, target: Path):
    """Rewrite an ONNX file with its weights in a separate, memory-mappable file."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    options.optimized_model_filepath = str(target)
    options.add_session_config_entry(
        "session.optimized_model_external_initializers_file_name", target.name + ".data")
    options.add_session_config_entry(
        "session.optimized_model_external_initializers_min_size_in_bytes", "1024")
    ort.InferenceSession(str(source), options, providers=["CPUExecutionProvider"])


def open_session(path: Path):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _embedder_path() -> Path:
    return models_dir() / "embedder.onnx"


def embedder_ready() -> bool:
    return _embedder_path().exists() and (models_dir() / VOCAB_FILE).exists()


def prepare_embedder():
    """Download and convert once. Runs while the Docker image is built."""
    _download(VOCAB_FILE)
    if not _embedder_path().exists():
        source = _download(EMBEDDER_FILE)
        make_mappable(source, _embedder_path())
        source.unlink()  # only the converted copy is used


def encode(text: str) -> list[int]:
    """Token ids identical to the model's own Hugging Face tokenizer."""
    global _vocab
    with _lock:
        if _vocab is None:
            import sentencepiece
            _vocab = sentencepiece.SentencePieceProcessor(model_file=str(_download(VOCAB_FILE)))
    # XLM-R ids are shifted by one: 0 = <s>, 2 = </s>, 3 = <unk>
    pieces = [i + 1 if i else 3 for i in _vocab.encode(text)]
    return [0] + pieces[:MAX_TOKENS - 2] + [2]


def run(session, text: str):
    ids = np.array([encode(text)], dtype=np.int64)
    values = {"input_ids": ids, "attention_mask": np.ones_like(ids),
              "token_type_ids": np.zeros_like(ids)}
    return session.run(None, {i.name: values[i.name] for i in session.get_inputs()})


def embed_text(text: str):
    global _embedder
    with _lock:
        if _embedder is None:
            prepare_embedder()
            _embedder = open_session(_embedder_path())
    return run(_embedder, text)[0][0].mean(axis=0)  # mean pooling
