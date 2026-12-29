"""Turn one document into rows: the document, its ACL, and embedded chunks.

Used by the background worker. The ACL is written to its own table and never copied
into the chunks, so changing it later takes effect on the next request.
"""

from pgvector.psycopg import register_vector

CHUNK_CHARS = 600


def chunk(text: str) -> list[str]:
    """Pack paragraphs into chunks of about CHUNK_CHARS characters."""
    chunks, current = [], ""
    for para in (p.strip() for p in text.split("\n\n")):
        if not para:
            continue
        if current and len(current) + len(para) > CHUNK_CHARS:
            chunks.append(current)
            current = ""
        current = f"{current}\n\n{para}".strip()
    if current:
        chunks.append(current)
    return chunks


def ingest_document(conn, doc: dict, embedder) -> int:
    """Idempotent: re-ingesting a document replaces its chunks and ACL. Returns tokens used."""
    register_vector(conn)
    pieces = chunk(doc["body"])
    vectors, tokens = embedder.embed(pieces)
    with conn.transaction():
        conn.execute(
            "INSERT INTO documents (id, title, body, classification) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, body = EXCLUDED.body, "
            "classification = EXCLUDED.classification",
            (doc["id"], doc["title"], doc["body"], doc["classification"]),
        )
        conn.execute("DELETE FROM document_acl WHERE document_id = %s", (doc["id"],))
        for role in doc["roles"]:
            conn.execute("INSERT INTO document_acl VALUES (%s, %s)", (doc["id"], role))
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc["id"],))
        for ord_, (text, vec) in enumerate(zip(pieces, vectors)):
            conn.execute(
                "INSERT INTO chunks (document_id, ord, text, embedding) VALUES (%s, %s, %s, %s)",
                (doc["id"], ord_, text, vec),
            )
    return tokens
