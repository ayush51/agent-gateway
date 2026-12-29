"""How often does the right document rank first, or in the top 5? Offline hashed words vs Gemini.

  uv run python -m evals.retrieval

Retrieval only: no permissions and no database, so it isolates embedding quality. It needs
GEMINI_API_KEY and makes two embedding requests. The queries are written the way a customer or
agent would phrase them, not copied from titles.
"""

import math

from db.seed_data import documents
from gateway.embed import FakeEmbedder, GeminiEmbedder
from gateway.ingest import chunk

QUERIES = [
    ("webhooks stopped arriving", "Runbook: webhook retries failing"),
    ("password reset link expired", "Macro: password reset reply"),
    ("nobody can sign in", "Runbook: customer cannot log in"),
    ("charged twice this month", "Runbook: duplicate charge reported"),
    ("dashboard charts take a minute to load", "Runbook: slow dashboard loading"),
    ("CSV export never finishes", "Runbook: export job stuck"),
    ("I can see another company's invoices", "Runbook: cross-tenant data report"),
    ("how much does it cost", "Pricing plans overview"),
    ("how do I set up single sign-on", "Single sign-on setup guide"),
    ("what to do after customer data is exposed", "Customer data breach notification steps"),
    ("rotate our signing keys", "Signing key rotation schedule"),
    ("how long do you keep my data", "Data retention summary"),
    ("which countries can I host in", "Supported regions"),
    ("customer is disputing an invoice", "Invoice dispute procedure"),
    ("bank opened a dispute on a payment", "Chargeback handling steps"),
    ("limit on API calls per minute", "API rate limits"),
]


def cosine(a, b) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def evaluate(embedder) -> tuple[int, int]:
    pieces, owner = [], []
    for d in documents():
        for c in chunk(d["body"]):
            pieces.append(c)
            owner.append(d["title"])
    chunk_vecs, _ = embedder.embed(pieces)
    query_vecs, _ = embedder.embed([q for q, _ in QUERIES])
    top1 = top5 = 0
    for (q, want), qv in zip(QUERIES, query_vecs):
        ranked = []
        for title, cv in sorted(zip(owner, chunk_vecs), key=lambda t: -cosine(qv, t[1])):
            if title not in ranked:
                ranked.append(title)
        top1 += ranked[0] == want
        top5 += want in ranked[:5]
    return top1, top5


def main() -> None:
    print(f"{len(QUERIES)} queries over {len(documents())} documents")
    for name, embedder in (("hashed words (offline, used in tests)", FakeEmbedder()), ("Gemini embeddings", GeminiEmbedder())):
        top1, top5 = evaluate(embedder)
        print(f"  {name:<40} top-1 {top1}/{len(QUERIES)}   top-5 {top5}/{len(QUERIES)}")


if __name__ == "__main__":
    main()
