"""Text similarity via pure-Python TF-IDF and optional local Ollama embeddings."""

from __future__ import annotations

from collections import Counter
import logging
import math
import re
from typing import Sequence

import requests

from copilot.config import AIConfig

logger = logging.getLogger("copilot.scoring.similarity")

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "is", "it", "its", "of", "on", "or", "our", "that", "the", "their", "this",
    "to", "we", "will", "with", "you", "your",
}

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#.-]{0,30}")


def tokenize(text: str) -> list[str]:
    tokens = [tok.strip(".-") for tok in _TOKEN_RE.findall((text or "").lower())]
    return [t for t in tokens if len(t) >= 2 and t not in _STOPWORDS]


def cosine_dense(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


class TfidfSimilarity:
    """Zero-dependency smooth TF-IDF vectorizer + cosine similarity."""

    def __init__(self, documents: Sequence[str]) -> None:
        tokenized_docs = [tokenize(doc) for doc in documents]
        num_docs = max(1, len(tokenized_docs))
        df: Counter[str] = Counter()
        for toks in tokenized_docs:
            df.update(set(toks))
        self._idf: dict[str, float] = {
            term: 1.0 + math.log((1.0 + num_docs) / (1.0 + freq))
            for term, freq in df.items()
        }

    def vectorize(self, text: str) -> dict[str, float]:
        toks = tokenize(text)
        if not toks:
            return {}
        counts = Counter(toks)
        total = float(len(toks))
        vec: dict[str, float] = {}
        for term, cnt in counts.items():
            idf = self._idf.get(term, 1.0)
            vec[term] = (cnt / total) * idf
        return vec

    def similarity(self, text_a: str, text_b: str) -> float:
        va = self.vectorize(text_a)
        vb = self.vectorize(text_b)
        if not va or not vb:
            return 0.0
        if len(va) > len(vb):
            va, vb = vb, va
        dot = sum(val * vb.get(term, 0.0) for term, val in va.items())
        norm_a = math.sqrt(sum(v * v for v in va.values()))
        norm_b = math.sqrt(sum(v * v for v in vb.values()))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def fetch_ollama_embedding(
    text: str,
    ai_cfg: AIConfig,
    *,
    timeout_seconds: int = 10,
) -> list[float] | None:
    """Fetch an embedding vector from local Ollama; returns None cleanly on failure."""
    base = ai_cfg.ollama_base_url.rstrip("/")
    try:
        resp = requests.post(
            f"{base}/api/embed",
            json={"model": ai_cfg.ollama_embed_model, "input": text[:6000]},
            timeout=timeout_seconds,
        )
        if resp.status_code == 404:
            # Older Ollama fallback endpoint
            resp = requests.post(
                f"{base}/api/embeddings",
                json={"model": ai_cfg.ollama_embed_model, "prompt": text[:6000]},
                timeout=timeout_seconds,
            )
        if not (200 <= resp.status_code < 300):
            logger.warning("Ollama embedding HTTP %d; falling back to TF-IDF.", resp.status_code)
            return None
        payload = resp.json()
        embeddings = payload.get("embeddings")
        if isinstance(embeddings, list) and embeddings and isinstance(embeddings[0], list):
            return [float(x) for x in embeddings[0]]
        single = payload.get("embedding")
        if isinstance(single, list) and single:
            return [float(x) for x in single]
        return None
    except Exception as exc:
        logger.warning("Ollama embedding unavailable (%s); falling back to TF-IDF.", exc)
        return None
