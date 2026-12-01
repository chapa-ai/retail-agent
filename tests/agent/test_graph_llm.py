import time
import pytest
from unittest.mock import MagicMock
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.bq.client import MockBigQueryClient
from app.reports.models import Base, init_db
from app.llm.gemini import GeminiClient
from app.agent.graph import build_graph


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def mock_gemini():
    client = MagicMock(spec=GeminiClient)
    client.invoke_llm.return_value = "Total revenue was $12,450."
    return client


@pytest.fixture
def mock_chroma():
    client = MagicMock()
    collection = MagicMock()
    client.get_or_create_collection.return_value = collection
    collection.query.return_value = {
        "documents": [[]], "metadatas": [[]], "distances": [[]]
    }
    return client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def invoke_graph(graph, state_input: dict, session_id: str = "test-session"):
    config = {"configurable": {"thread_id": session_id}}
    return graph.invoke(state_input, config=config)


def make_initial_state(question: str = "", command: str | None = None) -> dict:
    return {
        "messages": [],
        "session_id": "test-session",
        "start_time": time.monotonic(),
        "question": question,
        "command": command,
        "rag_hit": False,
        "rag_result": None,
        "sql_generated": None,
        "sql_attempts": 0,
        "bq_result": None,
        "masked_result": None,
        "answer": None,
        "tables_used": None,
        "pending_delete_id": None,
        "pending_delete_ids": None,
        "confirmed": False,
        "status": "success",
        "bq_error": None,
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_rag_miss_happy_path(db_session, mock_gemini, mock_chroma):
    """Full RAG-miss path: question → SQL gen → execute → mask → synthesize → save to chromadb → log."""
    call_count = [0]

    def side_effect(prompt, on_wait=None):
        call_count[0] += 1
        if call_count[0] == 1:
            return "SELECT SUM(sale_price) FROM order_items LIMIT 1000"
        return "Total sales last month were $12,450."

    mock_gemini.invoke_llm.side_effect = side_effect

    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )

    state_input = make_initial_state(question="What were total sales last month?")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "success"
    assert result["answer"] is not None
    assert result["answer"] != ""


def test_out_of_scope_question(db_session, mock_gemini, mock_chroma):
    """Out-of-scope question is detected before any SQL is generated."""
    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(question="What is the weather in London?")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "out_of_scope"
    mock_gemini.invoke_llm.assert_not_called()


def test_chromadb_write_failure_non_fatal(db_session, mock_gemini, mock_chroma):
    """ChromaDB upsert failure during save_to_chromadb is non-fatal."""
    # Let the initial query succeed but upsert fail
    query_collection = MagicMock()
    query_collection.query.return_value = {
        "documents": [[]], "metadatas": [[]], "distances": [[]]
    }

    upsert_call_count = [0]

    def get_or_create_side_effect(name, **kwargs):
        upsert_call_count[0] += 1
        if upsert_call_count[0] == 1:
            # First call: RAG lookup — return a valid collection
            return query_collection
        # Second call: upsert — blow up
        raise Exception("ChromaDB down")

    mock_chroma.get_or_create_collection.side_effect = get_or_create_side_effect

    call_count = [0]

    def side_effect(prompt, on_wait=None):
        call_count[0] += 1
        if call_count[0] == 1:
            return "SELECT SUM(sale_price) FROM order_items LIMIT 1000"
        return "Total sales: $12,450"

    mock_gemini.invoke_llm.side_effect = side_effect

    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(question="What were total sales?")
    result = invoke_graph(graph, state_input)

    # Should still succeed despite ChromaDB upsert failure
    assert result["status"] == "success"


def test_save_to_chromadb_not_called_on_failure(db_session, mock_gemini, mock_chroma):
    """ChromaDB upsert should NOT be called when the query failed."""
    failing_bq = MagicMock()
    failing_bq.run_query.side_effect = Exception("BQ error")
    mock_gemini.invoke_llm.return_value = "SELECT 1 FROM orders LIMIT 1000"

    graph = build_graph(
        bq_client=failing_bq,
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(question="What is revenue?")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "failed"
    # upsert should NOT have been called — only RAG lookup may call get_or_create_collection
    # Verify the collection's upsert method was never invoked
    collection = mock_chroma.get_or_create_collection.return_value
    collection.upsert.assert_not_called()


def test_sql_retry_on_validation_failure(db_session, mock_gemini, mock_chroma):
    """A validation failure on attempt 1 triggers a retry with SQL_RETRY_PROMPT."""
    call_count = [0]

    def side_effect(prompt, on_wait=None):
        call_count[0] += 1
        if call_count[0] == 1:
            # First attempt: return forbidden SQL that fails validation
            return "DELETE FROM orders"
        if call_count[0] == 2:
            # Retry: return valid SQL
            return "SELECT COUNT(*) AS order_count FROM `bigquery-public-data.thelook_ecommerce.orders`"
        # Synthesis call
        return "There are 1,000 orders."

    mock_gemini.invoke_llm.side_effect = side_effect

    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(question="How many orders are there?")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "success"
    # At least 3 Gemini calls: fail → retry → synthesize
    assert call_count[0] >= 3


def test_command_list_no_reports(db_session, mock_gemini, mock_chroma):
    """/list command returns a 'no reports' message when DB is empty."""
    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(command="/list")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "success"
    assert "No saved reports" in result["answer"]
    mock_gemini.invoke_llm.assert_not_called()


def test_command_unknown(db_session, mock_gemini, mock_chroma):
    """An unrecognised slash command returns a failed status with a helpful message."""
    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(command="/unknown stuff")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "failed"
    assert "Unknown command" in result["answer"]


def test_llm_failure_in_generate_sql_returns_message(db_session, mock_gemini, mock_chroma):
    """When Gemini raises in generate_sql, user gets a clear error message."""
    mock_gemini.invoke_llm.side_effect = Exception("500 Internal Server Error")

    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(question="What is revenue?")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "failed"
    assert result["answer"] is not None
    assert "unavailable" in result["answer"].lower()


def test_llm_failure_in_synthesize_returns_message(db_session, mock_gemini, mock_chroma):
    """When Gemini raises in synthesize_answer, user gets a clear error message."""
    call_count = [0]

    def side_effect(prompt, on_wait=None):
        call_count[0] += 1
        if call_count[0] == 1:
            return "SELECT SUM(sale_price) FROM order_items LIMIT 1000"
        raise Exception("503 Service Unavailable")

    mock_gemini.invoke_llm.side_effect = side_effect

    graph = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(question="What were total sales?")
    result = invoke_graph(graph, state_input)

    assert result["answer"] is not None
    assert "unavailable" in result["answer"].lower()


def test_bq_failure_exhausted_retries_returns_message(db_session, mock_gemini, mock_chroma):
    """When BQ fails and retries are exhausted, user sees a clear error."""
    failing_bq = MagicMock()
    failing_bq.run_query.side_effect = Exception("Query timed out")
    mock_gemini.invoke_llm.return_value = "SELECT 1 FROM orders LIMIT 1000"

    graph = build_graph(
        bq_client=failing_bq,
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    state_input = make_initial_state(question="What is revenue?")
    result = invoke_graph(graph, state_input)

    assert result["status"] == "failed"
    assert result["answer"] is not None
    assert "couldn't" in result["answer"].lower()
