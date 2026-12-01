import asyncio
import pytest
from unittest.mock import MagicMock

from app.bq.client import MockBigQueryClient
from app.agent.graph import (
    build_graph,
    route_entry,
    route_after_rag,
    route_after_validate,
    route_after_execute,
    route_after_mask,
    route_after_command,
    route_after_confirm,
    MAX_SQL_RETRIES,
)


def make_state(**overrides) -> dict:
    base = {
        "messages": [],
        "session_id": "test-session",
        "start_time": 0.0,
        "question": "",
        "command": None,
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
    }
    base.update(overrides)
    return base


def test_build_graph_compiles():
    graph = build_graph(bq_client=MockBigQueryClient(), chroma_client=MagicMock(), db_session=MagicMock())
    assert graph is not None


def test_route_entry_question():
    state = make_state(question="What is revenue?", command=None)
    assert route_entry(state) == "rag_lookup"


def test_route_entry_command():
    state = make_state(command="/list")
    assert route_entry(state) == "handle_command"


def test_route_entry_delete_command():
    state = make_state(command="/delete 3")
    assert route_entry(state) == "handle_command"


def test_route_after_rag_hit():
    state = make_state(rag_hit=True)
    assert route_after_rag(state) == "execute_query"


def test_route_after_rag_miss():
    state = make_state(rag_hit=False)
    assert route_after_rag(state) == "generate_sql"


def test_route_after_rag_out_of_scope():
    state = make_state(rag_hit=False, status="out_of_scope")
    assert route_after_rag(state) == "log_session"


def test_route_after_validate_valid():
    state = make_state(status="success", sql_attempts=1)
    assert route_after_validate(state) == "execute_query"


def test_route_after_validate_failed_retry():
    state = make_state(status="failed", sql_attempts=1)
    assert route_after_validate(state) == "generate_sql"


def test_route_after_validate_failed_exhausted():
    state = make_state(status="failed", sql_attempts=MAX_SQL_RETRIES)
    assert route_after_validate(state) == "log_session"


def test_route_after_execute_success():
    state = make_state(status="success", sql_attempts=1)
    assert route_after_execute(state) == "mask_pii"


def test_route_after_execute_failed_retry():
    state = make_state(status="failed", sql_attempts=1)
    assert route_after_execute(state) == "generate_sql"


def test_route_after_execute_failed_exhausted():
    state = make_state(status="failed", sql_attempts=MAX_SQL_RETRIES)
    assert route_after_execute(state) == "log_session"


def test_route_after_command_no_delete():
    state = make_state(pending_delete_id=None)
    assert route_after_command(state) == "log_session"


def test_route_after_command_with_delete():
    state = make_state(pending_delete_id=3)
    assert route_after_command(state) == "confirm_delete"


def test_route_after_confirm_yes():
    state = make_state(confirmed=True)
    assert route_after_confirm(state) == "handle_command"


def test_route_after_confirm_no():
    state = make_state(confirmed=False)
    assert route_after_confirm(state) == "log_session"


def test_max_sql_retries_is_2():
    assert MAX_SQL_RETRIES == 2


# ---------------------------------------------------------------------------
# route_after_mask
# ---------------------------------------------------------------------------

def test_route_after_mask_success():
    state = make_state(status="success")
    assert route_after_mask(state) == "synthesize_answer"


def test_route_after_mask_all_pii():
    """All-PII result should skip synthesis and go to log."""
    state = make_state(status="out_of_scope")
    assert route_after_mask(state) == "log_session"


# ---------------------------------------------------------------------------
# NL delete routing (pending_delete_ids — plural)
# ---------------------------------------------------------------------------

def test_route_after_command_with_nl_delete_ids():
    """NL-delete sets pending_delete_ids (list), should route to confirm_delete."""
    state = make_state(pending_delete_ids=[1, 3, 5])
    assert route_after_command(state) == "confirm_delete"


def test_route_after_command_no_delete_ids():
    state = make_state(pending_delete_id=None, pending_delete_ids=None)
    assert route_after_command(state) == "log_session"


# ---------------------------------------------------------------------------
# Failure-path user-facing error messages
# ---------------------------------------------------------------------------

def test_node_validate_sets_answer_on_max_retries():
    """When validation fails at max retries, node_validate_sql sets an error message."""
    from app.agent.graph import node_validate_sql
    state = make_state(status="failed", sql_attempts=MAX_SQL_RETRIES, sql_generated="DELETE FROM orders")
    result = node_validate_sql(state)
    assert result["status"] == "failed"
    assert "couldn't build a valid query" in result.get("answer", "")


def test_node_execute_sets_answer_on_max_retries():
    """When BQ execution fails at max retries, node_execute_query sets an error message."""
    from app.agent.graph import node_execute_query
    from unittest.mock import MagicMock
    failing_bq = MagicMock()
    failing_bq.run_query.side_effect = Exception("timeout")
    state = make_state(
        status="success",
        sql_attempts=MAX_SQL_RETRIES,
        sql_generated="SELECT 1 FROM orders LIMIT 1000",
    )
    result = node_execute_query(state, bq_client=failing_bq)
    assert result["status"] == "failed"
    assert "couldn't execute" in result.get("answer", "")
    assert "timeout" in result.get("answer", "")
