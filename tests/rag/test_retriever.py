import hashlib
import pytest
from unittest.mock import MagicMock, patch, call

from app.rag.retriever import (
    query_golden_bucket,
    upsert_golden_bucket,
    _question_id,
    _distance_to_similarity,
    COLLECTION_NAME,
)


def make_mock_chroma(distance: float | None = None, empty: bool = False, raises: bool = False):
    """Build a mock chroma_client that returns controlled results."""
    client = MagicMock()
    collection = MagicMock()
    client.get_or_create_collection.return_value = collection

    if raises:
        collection.query.side_effect = Exception("ChromaDB unavailable")
    elif empty or distance is None:
        collection.query.return_value = {
            "documents": [[]],
            "metadatas": [[]],
            "distances": [[]],
        }
    else:
        collection.query.return_value = {
            "documents": [["What were total sales last month?"]],
            "metadatas": [[{
                "sql": "SELECT SUM(sale_price) FROM order_items LIMIT 1000",
                "report_summary": "Total sales: $12,450",
                "tables_used": "order_items",
                "created_at": "2026-11-26T00:00:00Z",
                "source": "seed",
            }]],
            "distances": [[distance]],
        }
    return client


def test_hit_above_threshold():
    """distance=0.08 → similarity=0.92 >= 0.90 → hit=True"""
    client = make_mock_chroma(distance=0.08)
    result = query_golden_bucket("What were total sales last month?", client)
    assert result["hit"] is True
    assert abs(result["similarity"] - 0.92) < 0.001
    assert result["sql"] is not None


def test_miss_below_threshold():
    """distance=0.15 → similarity=0.85 < 0.90 → hit=False"""
    client = make_mock_chroma(distance=0.15)
    result = query_golden_bucket("Something different", client)
    assert result["hit"] is False
    assert abs(result["similarity"] - 0.85) < 0.001


def test_exact_threshold_is_hit():
    """distance=0.10 → similarity=0.90 → hit=True (>= threshold)"""
    client = make_mock_chroma(distance=0.10)
    result = query_golden_bucket("Question", client)
    assert result["hit"] is True


def test_just_below_threshold_is_miss():
    """distance=0.101 → similarity=0.899 < 0.90 → hit=False"""
    client = make_mock_chroma(distance=0.101)
    result = query_golden_bucket("Question", client)
    assert result["hit"] is False


def test_cold_start_empty_collection():
    """Empty collection → miss with similarity=0.0, no exception."""
    client = make_mock_chroma(empty=True)
    result = query_golden_bucket("Any question", client)
    assert result["hit"] is False
    assert result["similarity"] == 0.0
    assert result["sql"] is None


def test_chromadb_error_returns_miss():
    """ChromaDB error → miss with similarity=0.0, no exception propagated."""
    client = make_mock_chroma(raises=True)
    result = query_golden_bucket("Any question", client)
    assert result["hit"] is False
    assert result["similarity"] == 0.0


def test_upsert_calls_collection_with_correct_id():
    client = MagicMock()
    collection = MagicMock()
    client.get_or_create_collection.return_value = collection

    upsert_golden_bucket(
        question="What were total sales last month?",
        sql="SELECT SUM(sale_price) FROM order_items LIMIT 1000",
        report_summary="Total sales: $12,450",
        tables_used="order_items",
        chroma_client=client,
        source="seed",
    )

    collection.upsert.assert_called_once()
    call_kwargs = collection.upsert.call_args
    ids = call_kwargs[1].get("ids") or call_kwargs[0][0]
    # ID should be sha256 of normalized question truncated to 16 chars
    expected_id = _question_id("What were total sales last month?")
    assert ids == [expected_id]


def test_upsert_non_fatal_on_error():
    """ChromaDB error during upsert must not propagate."""
    client = MagicMock()
    client.get_or_create_collection.side_effect = Exception("connection refused")
    # Should not raise
    upsert_golden_bucket("q", "SELECT 1", "summary", "orders", client)


def test_question_id_deterministic():
    q = "What were total sales?"
    assert _question_id(q) == _question_id(q)
    assert len(_question_id(q)) == 16


def test_question_id_normalized():
    """Whitespace and case differences produce same ID."""
    assert _question_id("What were total sales?") == _question_id("  WHAT WERE TOTAL SALES?  ")


def test_threshold_from_parameter():
    """Custom threshold is respected."""
    client = make_mock_chroma(distance=0.15)  # similarity=0.85
    result = query_golden_bucket("Q", client, threshold=0.80)
    assert result["hit"] is True  # 0.85 >= 0.80


def test_distance_to_similarity():
    assert _distance_to_similarity(0.0) == 1.0
    assert _distance_to_similarity(0.10) == pytest.approx(0.90)
    assert _distance_to_similarity(1.0) == 0.0
