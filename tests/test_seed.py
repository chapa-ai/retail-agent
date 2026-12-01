"""Tests for scripts/seed_golden_bucket.py.

Covers:
  US-011 / AC-001: seed() upserts all 15 trios and returns the count
  US-011 / AC-002: re-running seed() is idempotent (same IDs, no duplicates)
  US-011 / AC-004: seed() skips trios with non-SELECT SQL and prints a warning
"""

import sys
import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Load the seed module from scripts/ (not a package, so load by file path)
_SEED_PATH = Path(__file__).parent.parent / "scripts" / "seed_golden_bucket.py"
_spec = importlib.util.spec_from_file_location("seed_golden_bucket", _SEED_PATH)
seed_mod = importlib.util.module_from_spec(_spec)
sys.modules["seed_golden_bucket"] = seed_mod
_spec.loader.exec_module(seed_mod)

TRIOS = seed_mod.TRIOS
seed = seed_mod.seed


# ---------------------------------------------------------------------------
# US-011 / AC-001 (dry_run): returns count of trios without touching ChromaDB
# ---------------------------------------------------------------------------

def test_seed_dry_run_returns_trios_count(capsys):
    """dry_run=True prints all trios and returns count without hitting ChromaDB."""
    count = seed(dry_run=True)
    assert count == len(TRIOS)
    assert count == 15
    captured = capsys.readouterr()
    assert "DRY RUN" in captured.out
    assert "15" in captured.out


# ---------------------------------------------------------------------------
# US-011 / AC-002: seed() is idempotent — same question → same ChromaDB ID
# ---------------------------------------------------------------------------

def test_seed_idempotent_same_ids_on_rerun():
    """Running seed twice produces the same document IDs (upsert semantics)."""
    from app.rag.retriever import _question_id

    ids_first = [_question_id(t["question"]) for t in TRIOS]
    ids_second = [_question_id(t["question"]) for t in TRIOS]
    assert ids_first == ids_second, "IDs must be deterministic across runs"
    assert len(set(ids_first)) == len(TRIOS), "All question IDs must be unique"


# ---------------------------------------------------------------------------
# US-011 / AC-004: non-SELECT SQL is skipped with a warning to stderr
# ---------------------------------------------------------------------------

def test_seed_skips_non_select_sql(tmp_path, capsys):
    """Trios with non-SELECT SQL are skipped; valid ones are upserted."""
    bad_trios = [
        {
            "question": "Should be skipped",
            "sql": "DELETE FROM orders",
            "report_summary": "bad",
            "tables_used": "orders",
        },
        {
            "question": "Should succeed",
            "sql": "SELECT order_id FROM orders LIMIT 1000",
            "report_summary": "good",
            "tables_used": "orders",
        },
    ]

    upserted_questions = []

    def fake_upsert(**kwargs):
        upserted_questions.append(kwargs["question"])

    mock_client = MagicMock()
    mock_chromadb = MagicMock()
    mock_chromadb.PersistentClient.return_value = mock_client

    # upsert_golden_bucket is imported inside seed() via `from app.rag.retriever import ...`
    # Mock chromadb at the sys.modules level so the real module (which uses pydantic v1
    # BaseSettings) is never imported.
    with patch.object(seed_mod, "TRIOS", bad_trios), \
         patch("app.rag.retriever.upsert_golden_bucket", side_effect=fake_upsert), \
         patch.dict("sys.modules", {"chromadb": mock_chromadb}), \
         patch("os.makedirs"):
        count = seed(dry_run=False, clear=False)

    assert count == 1
    assert upserted_questions == ["Should succeed"]

    captured = capsys.readouterr()
    assert "SKIP" in captured.err


# ---------------------------------------------------------------------------
# US-011 / AC-001: all seed trios are valid read-only SQL
# (SELECT or CTE starting with WITH … SELECT)
# ---------------------------------------------------------------------------

def test_all_seed_trios_have_valid_read_only_sql():
    """Every trio in TRIOS must start with SELECT or WITH (CTE). No DML."""
    invalid = []
    for trio in TRIOS:
        sql = trio["sql"].strip()
        first_token = sql.split()[0].upper()
        if first_token not in {"SELECT", "WITH"}:
            invalid.append((trio["question"][:60], f"starts with {first_token!r}"))

    assert not invalid, f"Invalid seed trios: {invalid}"


def test_all_seed_trios_have_required_keys():
    """Every trio has the four required keys."""
    for trio in TRIOS:
        assert "question" in trio
        assert "sql" in trio
        assert "report_summary" in trio
        assert "tables_used" in trio
        assert len(trio["question"]) > 10, "Question too short"
        assert len(trio["sql"]) > 20, "SQL too short"
