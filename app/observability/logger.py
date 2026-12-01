import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def _question_hash(question: str) -> str:
    """SHA-256 of normalized (stripped, lowercased) question, first 16 hex chars."""
    normalized = question.strip().lower()
    return hashlib.sha256(normalized.encode()).hexdigest()[:16]


def log_session(
    session_id: str,
    question: str,
    rag_hit: bool,
    sql_generated: Optional[str],
    retry_count: int,
    bq_rows_returned: Optional[int],
    latency_ms: int,
    status: str,
    log_dir: str = "logs",
) -> None:
    """Write one JSONL log entry for a completed agent cycle.

    The entry contains exactly the nine fields defined in the observability NFR.
    Raw question text is never written — only its hash.
    Failures are non-fatal: errors go to stderr, function returns normally.

    Args:
        session_id: UUID4 string for the current CLI session.
        question: The raw question text (hashed before logging, never stored raw).
        rag_hit: Whether the Golden Bucket returned a cache hit.
        sql_generated: Final SQL used, or None if not applicable.
        retry_count: Number of SQL retries (0–2).
        bq_rows_returned: Row count from BigQuery, or None on failure.
        latency_ms: Wall-clock milliseconds for the full cycle.
        status: One of "success", "failed", "out_of_scope", "cancelled".
        log_dir: Directory to write log files. Created if it does not exist.
    """
    entry = {
        "session_id": session_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "question_hash": _question_hash(question),
        "rag_hit": rag_hit,
        "sql_generated": sql_generated,
        "retry_count": retry_count,
        "bq_rows_returned": bq_rows_returned,
        "latency_ms": latency_ms,
        "status": status,
    }
    try:
        log_path = Path(log_dir) / f"session_{session_id}.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as exc:
        print(f"[logging error] Could not write session log: {exc}", file=sys.stderr)
