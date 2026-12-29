"""Embedding providers behind one tiny interface: embed(texts) -> (vectors, tokens_used).

Permission filtering never depends on embedding quality, so tests and CI use the
deterministic FakeEmbedder (hashed bag of words). The demo can use Gemini.
"""

import hashlib
import math
import os
import re

from gateway.config import load_env

DIM = 256


class FakeEmbedder:
    """Hashed bag of words. Texts that share words get similar vectors. Free and offline."""

    def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        return [self._one(t) for t in texts], 0

    @staticmethod
    def _one(text: str) -> list[float]:
        vec = [0.0] * DIM
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            h = hashlib.sha256(tok.encode()).digest()
            vec[int.from_bytes(h[:4], "big") % DIM] += 1.0 if h[4] & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in vec))
        if norm == 0:
            vec[0], norm = 1.0, 1.0  # cosine distance is undefined for the zero vector
        return [x / norm for x in vec]


class GeminiEmbedder:
    """Calls the Gemini embedding API. Pace calls: the free tier allows 15 requests a minute."""

    def __init__(self) -> None:
        from google import genai

        load_env()
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        self.model = os.environ.get("EMBED_MODEL", "gemini-embedding-001")

    def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        from google.genai import types

        res = self.client.models.embed_content(
            model=self.model,
            contents=texts,
            config=types.EmbedContentConfig(output_dimensionality=DIM),
        )
        vectors = [e.values for e in res.embeddings]
        tokens = sum(len(t.split()) for t in texts)  # rough count; the API does not return usage
        return vectors, tokens


def get_embedder():
    return GeminiEmbedder() if os.environ.get("EMBEDDER") == "gemini" else FakeEmbedder()
