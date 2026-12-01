import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from app.observability.logger import log_session, _question_hash


def test_log_creates_file(tmp_path):
    log_session(
        session_id="sess-001",
        question="What is total revenue?",
        rag_hit=False,
        sql_generated="SELECT SUM(sale_price) FROM order_items LIMIT 1000",
        retry_count=0,
        bq_rows_returned=1,
        latency_ms=1200,
        status="success",
        log_dir=str(tmp_path),
    )
    log_file = tmp_path / "session_sess-001.jsonl"
    assert log_file.exists()


def test_log_entry_is_valid_json(tmp_path):
    log_session(
        session_id="sess-002",
        question="Top products?",
        rag_hit=True,
        sql_generated=None,
        retry_count=0,
        bq_rows_returned=5,
        latency_ms=800,
        status="success",
        log_dir=str(tmp_path),
    )
    log_file = tmp_path / "session_sess-002.jsonl"
    entry = json.loads(log_file.read_text().strip())
    assert isinstance(entry, dict)


def test_log_entry_has_exactly_nine_fields(tmp_path):
    log_session(
        session_id="sess-003",
        question="q",
        rag_hit=False,
        sql_generated="SELECT 1",
        retry_count=1,
        bq_rows_returned=0,
        latency_ms=500,
        status="success",
        log_dir=str(tmp_path),
    )
    entry = json.loads((tmp_path / "session_sess-003.jsonl").read_text().strip())
    assert set(entry.keys()) == {
        "session_id", "timestamp_utc", "question_hash",
        "rag_hit", "sql_generated", "retry_count",
        "bq_rows_returned", "latency_ms", "status",
    }


def test_raw_question_not_in_log(tmp_path):
    question = "super_secret_question_xyzzy"
    log_session(
        session_id="sess-004",
        question=question,
        rag_hit=False,
        sql_generated="SELECT 1",
        retry_count=0,
        bq_rows_returned=1,
        latency_ms=100,
        status="success",
        log_dir=str(tmp_path),
    )
    content = (tmp_path / "session_sess-004.jsonl").read_text()
    assert question not in content


def test_question_hash_correctness(tmp_path):
    question = "  What is revenue?  "
    normalized = question.strip().lower()
    expected_hash = hashlib.sha256(normalized.encode()).hexdigest()[:16]
    log_session(
        session_id="sess-005",
        question=question,
        rag_hit=False,
        sql_generated=None,
        retry_count=0,
        bq_rows_returned=None,
        latency_ms=200,
        status="failed",
        log_dir=str(tmp_path),
    )
    entry = json.loads((tmp_path / "session_sess-005.jsonl").read_text().strip())
    assert entry["question_hash"] == expected_hash


def test_bq_rows_returned_none_serializes_as_null(tmp_path):
    log_session(
        session_id="sess-006",
        question="q",
        rag_hit=False,
        sql_generated=None,
        retry_count=2,
        bq_rows_returned=None,
        latency_ms=300,
        status="failed",
        log_dir=str(tmp_path),
    )
    entry = json.loads((tmp_path / "session_sess-006.jsonl").read_text().strip())
    assert entry["bq_rows_returned"] is None


def test_multiple_calls_append_to_same_file(tmp_path):
    for i in range(3):
        log_session(
            session_id="sess-007",
            question=f"question {i}",
            rag_hit=False,
            sql_generated="SELECT 1",
            retry_count=0,
            bq_rows_returned=1,
            latency_ms=100,
            status="success",
            log_dir=str(tmp_path),
        )
    lines = (tmp_path / "session_sess-007.jsonl").read_text().strip().split("\n")
    assert len(lines) == 3
    for line in lines:
        assert isinstance(json.loads(line), dict)


def test_unwritable_dir_does_not_raise(tmp_path, capsys):
    # Use a path that cannot be created
    bad_dir = "/proc/nonexistent_test_dir_xyz"
    # Should not raise
    log_session(
        session_id="sess-008",
        question="q",
        rag_hit=False,
        sql_generated=None,
        retry_count=0,
        bq_rows_returned=None,
        latency_ms=100,
        status="failed",
        log_dir=bad_dir,
    )
    captured = capsys.readouterr()
    assert "logging error" in captured.err


def test_question_hash_length():
    assert len(_question_hash("any question")) == 16


def test_question_hash_normalized():
    assert _question_hash("Revenue?") == _question_hash("  revenue?  ")


# ---------------------------------------------------------------------------
# US-006 / AC-005: retry exhaustion log fields
# ---------------------------------------------------------------------------

def test_retry_exhaustion_log_has_correct_fields(tmp_path):
    """When all SQL retries are exhausted the log must record retry_count=2, status='failed'."""
    log_session(
        session_id="sess-retry",
        question="What is revenue?",
        rag_hit=False,
        sql_generated="SELECT bad SQL that failed",
        retry_count=2,
        bq_rows_returned=None,
        latency_ms=3200,
        status="failed",
        log_dir=str(tmp_path),
    )
    entry = json.loads((tmp_path / "session_sess-retry.jsonl").read_text().strip())
    assert entry["retry_count"] == 2
    assert entry["status"] == "failed"
    assert entry["bq_rows_returned"] is None
    assert entry["sql_generated"] == "SELECT bad SQL that failed"


def test_successful_cycle_log_has_correct_fields(tmp_path):
    """US-009 / AC-002: status='success' and latency_ms is a positive integer."""
    log_session(
        session_id="sess-ok",
        question="Top categories?",
        rag_hit=True,
        sql_generated="SELECT category FROM products LIMIT 1000",
        retry_count=0,
        bq_rows_returned=5,
        latency_ms=850,
        status="success",
        log_dir=str(tmp_path),
    )
    entry = json.loads((tmp_path / "session_sess-ok.jsonl").read_text().strip())
    assert entry["status"] == "success"
    assert isinstance(entry["latency_ms"], int)
    assert entry["latency_ms"] > 0
    assert entry["rag_hit"] is True
