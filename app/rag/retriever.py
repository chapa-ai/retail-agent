import hashlib
import logging
from typing import Optional
from typing_extensions import TypedDict

logger = logging.getLogger(__name__)

COLLECTION_NAME = "golden_bucket"


class GoldenBucketResult(TypedDict):
    hit: bool
    sql: Optional[str]
    report_summary: Optional[str]
    similarity: float


def _question_id(question: str) -> str:
    """Deterministic document ID: SHA-256 of normalized question, truncated to 16 hex chars."""
    normalized = question.strip().lower()
    return hashlib.sha256(normalized.encode()).hexdigest()[:16]


def _distance_to_similarity(distance: float) -> float:
    """Convert ChromaDB cosine distance (0=identical, 2=opposite) to similarity (1.0=identical)."""
    return 1.0 - distance


def query_golden_bucket(
    question: str,
    chroma_client,
    threshold: float = 0.90,
) -> GoldenBucketResult:
    """Search the Golden Bucket for a similar past question.

    Args:
        question: The user's natural language question.
        chroma_client: A chromadb client instance.
        threshold: Cosine similarity threshold (default 0.90). Hit if similarity >= threshold.

    Returns:
        GoldenBucketResult with hit=True if a similar enough entry is found.
    """
    miss: GoldenBucketResult = {"hit": False, "sql": None, "report_summary": None, "similarity": 0.0}

    try:
        collection = chroma_client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
        results = collection.query(
            query_texts=[question],
            n_results=1,
            include=["documents", "metadatas", "distances"],
        )

        docs = results.get("documents", [[]])[0]
        if not docs:
            return miss

        distance = results["distances"][0][0]
        similarity = _distance_to_similarity(distance)

        if similarity < threshold:
            return {"hit": False, "sql": None, "report_summary": None, "similarity": similarity}

        metadata = results["metadatas"][0][0]
        return {
            "hit": True,
            "sql": metadata.get("sql"),
            "report_summary": metadata.get("report_summary"),
            "similarity": similarity,
        }

    except Exception as exc:
        logger.warning("ChromaDB query failed: %s", exc)
        return miss


def upsert_golden_bucket(
    question: str,
    sql: str,
    report_summary: str,
    tables_used: str,
    chroma_client,
    source: str = "auto",
) -> None:
    """Write a successful Q→SQL→Report trio to the Golden Bucket.

    Non-fatal: logs WARN on ChromaDB error, never raises.

    Args:
        question: The natural language question (used as embedding source).
        sql: The validated SELECT SQL that answered the question.
        report_summary: PII-masked summary of the result (never raw PII).
        tables_used: Comma-separated table names referenced in the SQL.
        chroma_client: A chromadb client instance.
        source: "seed" for analyst-seeded entries, "auto" for auto-saved.
    """
    try:
        from datetime import datetime, timezone
        collection = chroma_client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
        doc_id = _question_id(question)
        collection.upsert(
            ids=[doc_id],
            documents=[question],
            metadatas=[{
                "sql": sql,
                "report_summary": report_summary,
                "tables_used": tables_used,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "source": source,
            }],
        )
    except Exception as exc:
        logger.warning("ChromaDB upsert failed: %s", exc)
