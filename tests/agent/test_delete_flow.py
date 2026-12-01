import time
import pytest
from unittest.mock import MagicMock
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from langgraph.types import Command

from app.bq.client import MockBigQueryClient
from app.reports.models import Base, init_db
from app.reports.crud import save_report, get_report, list_reports
from app.llm.gemini import GeminiClient
from app.agent.graph import build_graph


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def graph_with_report(db_session):
    """Build graph and pre-seed a report to delete."""
    report = save_report(db_session, name="Test Report", question="What is revenue?", answer="$1M")
    mock_chroma = MagicMock()
    mock_chroma.get_or_create_collection.return_value = MagicMock()
    mock_gemini = MagicMock(spec=GeminiClient)
    g = build_graph(
        bq_client=MockBigQueryClient(),
        chroma_client=mock_chroma,
        db_session=db_session,
        gemini_client=mock_gemini,
    )
    return g, report.id, db_session


def make_delete_state(report_id: int) -> dict:
    return {
        "messages": [],
        "session_id": "delete-test",
        "start_time": time.monotonic(),
        "question": "",
        "command": f"/delete {report_id}",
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


def test_delete_pauses_at_interrupt(graph_with_report):
    """Graph pauses at confirm_delete and returns an interrupt payload."""
    graph, report_id, db_session = graph_with_report
    config = {"configurable": {"thread_id": "delete-test"}}
    state_input = make_delete_state(report_id)

    # First invoke — should pause at interrupt
    result = graph.invoke(state_input, config=config)
    # LangGraph returns the state; the graph is paused waiting for resume
    # The pending_delete_id should be set
    assert result.get("pending_delete_id") == report_id


def test_delete_yes_confirmation_deletes_report(graph_with_report):
    """Resuming with YES deletes the report."""
    graph, report_id, db_session = graph_with_report
    config = {"configurable": {"thread_id": "delete-test-yes"}}

    # First invoke — pause
    state_input = make_delete_state(report_id)
    graph.invoke(state_input, config=config)

    # Resume with YES
    result = graph.invoke(Command(resume="YES"), config=config)

    assert get_report(db_session, report_id) is None
    assert "deleted" in (result.get("answer") or "").lower()


def test_delete_non_yes_cancels(graph_with_report):
    """Resuming with anything other than YES cancels deletion."""
    graph, report_id, db_session = graph_with_report
    config = {"configurable": {"thread_id": "delete-test-no"}}

    state_input = make_delete_state(report_id)
    graph.invoke(state_input, config=config)

    result = graph.invoke(Command(resume="no"), config=config)

    # Report must still exist
    assert get_report(db_session, report_id) is not None
    assert result.get("status") == "cancelled"


def test_delete_lowercase_yes_cancels(graph_with_report):
    """Lowercase 'yes' does NOT confirm — must be exact uppercase 'YES'."""
    graph, report_id, db_session = graph_with_report
    config = {"configurable": {"thread_id": "delete-test-lower"}}

    state_input = make_delete_state(report_id)
    graph.invoke(state_input, config=config)

    result = graph.invoke(Command(resume="yes"), config=config)
    assert get_report(db_session, report_id) is not None
    assert result.get("status") == "cancelled"


def test_delete_blank_input_cancels(graph_with_report):
    """Blank input cancels deletion."""
    graph, report_id, db_session = graph_with_report
    config = {"configurable": {"thread_id": "delete-test-blank"}}

    state_input = make_delete_state(report_id)
    graph.invoke(state_input, config=config)

    result = graph.invoke(Command(resume=""), config=config)
    assert get_report(db_session, report_id) is not None


def test_delete_nonexistent_report_no_interrupt(graph_with_report):
    """Deleting a non-existent report returns error without pausing at interrupt."""
    graph, report_id, db_session = graph_with_report
    config = {"configurable": {"thread_id": "delete-test-missing"}}

    state_input = make_delete_state(99999)
    result = graph.invoke(state_input, config=config)

    assert "not found" in (result.get("answer") or "").lower()
    # pending_delete_id should NOT be set (no interrupt fired)
    assert result.get("pending_delete_id") is None
