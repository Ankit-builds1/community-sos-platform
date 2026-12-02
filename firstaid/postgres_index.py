"""Exact parent-guide cosine retrieval using PostgreSQL and the vector extension."""
import json

from django.db import connection, transaction
from django.core.exceptions import ImproperlyConfigured


def require_postgres():
    if connection.vendor != "postgresql":
        raise ImproperlyConfigured("The pgvector backend requires a PostgreSQL DATABASE_URL.")


def publish(matrix, parents, guides):
    require_postgres()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(738429017)")
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS firstaid_vector_guide (
                id integer PRIMARY KEY, payload jsonb NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS firstaid_vector_piece (
                guide_id integer NOT NULL REFERENCES firstaid_vector_guide(id),
                embedding vector(384) NOT NULL
            )
        """)
        cursor.execute("DELETE FROM firstaid_vector_piece")
        cursor.execute("DELETE FROM firstaid_vector_guide")
        cursor.executemany("INSERT INTO firstaid_vector_guide VALUES (%s, %s::jsonb)",
                           [(i, json.dumps(guide)) for i, guide in enumerate(guides)])
        cursor.executemany("INSERT INTO firstaid_vector_piece VALUES (%s, %s::vector)",
                           [(int(parent), json.dumps(vector.tolist()))
                            for parent, vector in zip(parents, matrix, strict=True)])


def nearest(vector, k):
    require_postgres()
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT g.payload::text, 1 - ranked.distance
            FROM (
                SELECT guide_id, MIN(embedding <=> %s::vector) AS distance
                FROM firstaid_vector_piece GROUP BY guide_id
            ) ranked JOIN firstaid_vector_guide g ON g.id = ranked.guide_id
            ORDER BY ranked.distance, g.id LIMIT %s
        """, [json.dumps(vector.tolist()), k])
        rows = cursor.fetchall()
    if not rows:
        raise RuntimeError("Empty pgvector index. Run build_firstaid_index before enabling it.")
    return [{**json.loads(payload), "score": float(score)} for payload, score in rows]
