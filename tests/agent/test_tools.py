import pytest
from unittest.mock import MagicMock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.reports.models import Base, init_db
from app.bq.client import MockBigQueryClient, BQExecutionError
from app.bq.validator import SQLValidationError
from app.bq.masker import AllPIIError
from app.agent.tools import (
    make_run_sql_tool,
    make_query_golden_bucket_tool,
    make_save_report_tool,
    make_list_reports_tool,
    make_view_report_tool,
    make_delete_report_tool,
    make_execute_delete_tool,
    make_set_preference_tool,
    make_get_preferences_tool,
    make_export_report_tool,
)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    with Session(engine) as s:
        yield s


# --- run_sql ---

def test_run_sql_valid_query_returns_masked_rows():
    bq_client = MockBigQueryClient()
    tool = make_run_sql_tool(bq_client)
    result = tool("SELECT order_id, status FROM orders")
    assert isinstance(result, dict)
    assert "rows" in result
    assert "row_count" in result
    assert result["row_count"] == len(result["rows"])
    # Ensure no PII leaked (order_id and status are safe)
    for row in result["rows"]:
        assert "email" not in row


def test_run_sql_select_star_blocked():
    """SELECT * is blocked by the validator to prevent PII leaks."""
    bq_client = MockBigQueryClient()
    tool = make_run_sql_tool(bq_client)
    with pytest.raises(SQLValidationError, match="SELECT \\*"):
        tool("SELECT * FROM users LIMIT 5")


def test_run_sql_pii_columns_masked():
    """The validator blocks PII columns in SQL; mask_pii is the defence-in-depth layer.

    Test mask_pii directly since the validator now catches PII before execution.
    """
    from app.bq.masker import mask_pii
    rows = [{"id": 101, "country": "USA", "email": "alice@example.com"}]
    masked = mask_pii(rows)
    assert masked[0]["id"] == 101
    assert masked[0]["country"] == "USA"
    assert masked[0]["email"] == "[REDACTED]"


def test_run_sql_invalid_sql_raises():
    bq_client = MockBigQueryClient()
    tool = make_run_sql_tool(bq_client)
    with pytest.raises(SQLValidationError):
        tool("DELETE FROM orders")


def test_run_sql_pii_column_blocked_at_validator():
    """The validator now catches PII column selection (via sqlglot AST) before BQ runs."""
    bq_client = MagicMock()
    tool = make_run_sql_tool(bq_client)
    with pytest.raises(SQLValidationError, match="PII column"):
        tool("SELECT email, first_name FROM users LIMIT 1000")
    # BQ should never be called because validation fails first
    bq_client.run_query.assert_not_called()


# --- query_golden_bucket ---

def test_query_golden_bucket_hit():
    mock_chroma = MagicMock()
    collection = MagicMock()
    mock_chroma.get_or_create_collection.return_value = collection
    collection.query.return_value = {
        "documents": [["Total sales?"]],
        "metadatas": [[{"sql": "SELECT SUM(sale_price) FROM order_items LIMIT 1000", "report_summary": "summary"}]],
        "distances": [[0.05]],
    }
    tool = make_query_golden_bucket_tool(mock_chroma)
    result = tool("What were total sales?")
    assert result["hit"] is True


def test_query_golden_bucket_miss():
    mock_chroma = MagicMock()
    collection = MagicMock()
    mock_chroma.get_or_create_collection.return_value = collection
    collection.query.return_value = {
        "documents": [[]], "metadatas": [[]], "distances": [[]]
    }
    tool = make_query_golden_bucket_tool(mock_chroma)
    result = tool("Something totally unrelated")
    assert result["hit"] is False


# --- save_report ---

def test_save_report_returns_confirmation(db_session):
    tool = make_save_report_tool(db_session)
    result = tool("Q1 Revenue", "What is Q1 revenue?", "Revenue was $1M")
    assert "saved" in result.lower()
    assert "ID" in result


def test_save_report_with_sql(db_session):
    tool = make_save_report_tool(db_session)
    result = tool("Revenue", "Revenue?", "answer", sql_used="SELECT SUM(sale_price) FROM order_items LIMIT 1000")
    assert "saved" in result.lower()


# --- list_reports ---

def test_list_reports_empty(db_session):
    tool = make_list_reports_tool(db_session)
    result = tool()
    assert result == "No saved reports yet."


def test_list_reports_shows_reports(db_session):
    save_tool = make_save_report_tool(db_session)
    save_tool("Report A", "Question A?", "Answer A")
    list_tool = make_list_reports_tool(db_session)
    result = list_tool()
    assert "Report A" in result


# --- view_report ---

def test_view_report_found(db_session):
    save_tool = make_save_report_tool(db_session)
    save_tool("My Report", "Question?", "The answer")
    # Get the saved ID
    from app.reports.crud import list_reports
    reports = list_reports(db_session)
    view_tool = make_view_report_tool(db_session)
    result = view_tool(reports[0].id)
    assert "My Report" in result
    assert "The answer" in result


def test_view_report_not_found(db_session):
    tool = make_view_report_tool(db_session)
    result = tool(999)
    assert "not found" in result.lower()


# --- delete_report ---

def test_delete_report_sets_pending_id(db_session):
    save_tool = make_save_report_tool(db_session)
    save_tool("ToDelete", "q", "a")
    from app.reports.crud import list_reports
    reports = list_reports(db_session)
    delete_tool = make_delete_report_tool(db_session)
    result = delete_tool(reports[0].id)
    # Should return a state dict with pending_delete_id — NOT actually delete
    assert isinstance(result, dict)
    assert result.get("pending_delete_id") == reports[0].id


def test_delete_report_not_found_returns_error(db_session):
    tool = make_delete_report_tool(db_session)
    result = tool(999)
    assert "not found" in result.get("answer", "").lower()


def test_delete_report_does_not_call_crud_delete(db_session):
    """Ensure delete_report tool never actually deletes — interrupt gating."""
    save_tool = make_save_report_tool(db_session)
    save_tool("Protected", "q", "a")
    from app.reports.crud import list_reports, get_report
    reports = list_reports(db_session)
    report_id = reports[0].id
    delete_tool = make_delete_report_tool(db_session)
    delete_tool(report_id)
    # Report must still exist
    assert get_report(db_session, report_id) is not None


# --- set_preference ---

def test_set_preference_valid_key(db_session):
    tool = make_set_preference_tool(db_session)
    result = tool("verbosity", "brief")
    assert "set" in result.lower()


def test_set_preference_invalid_key(db_session):
    tool = make_set_preference_tool(db_session)
    result = tool("unknown_key", "value")
    assert "unknown" in result.lower()
    assert "unknown_key" in result


# --- get_preferences ---

def test_get_preferences_empty(db_session):
    tool = make_get_preferences_tool(db_session)
    result = tool()
    assert "not set" in result.lower()


def test_get_preferences_after_set(db_session):
    set_tool = make_set_preference_tool(db_session)
    set_tool("verbosity", "detailed")
    get_tool = make_get_preferences_tool(db_session)
    result = get_tool()
    assert "detailed" in result


# --- export_report ---

def test_export_report_not_found(db_session, tmp_path):
    tool = make_export_report_tool(db_session, exports_dir=str(tmp_path))
    result = tool(999)
    assert "not found" in result.lower()


def test_export_report_creates_file(db_session, tmp_path):
    save_tool = make_save_report_tool(db_session)
    save_tool("Top Revenue", "What is top revenue?", "Revenue was $1M", sql_used="SELECT SUM(sale_price) FROM order_items LIMIT 1000")
    from app.reports.crud import list_reports
    reports = list_reports(db_session)
    report_id = reports[0].id

    exports_dir = str(tmp_path / "exports")
    tool = make_export_report_tool(db_session, exports_dir=exports_dir)
    result = tool(report_id)

    assert result.startswith("Report exported to")
    assert "top_revenue.md" in result

    import os
    filepath = os.path.join(exports_dir, "top_revenue.md")
    assert os.path.exists(filepath)


def test_export_report_markdown_content(db_session, tmp_path):
    save_tool = make_save_report_tool(db_session)
    save_tool("Q1 Sales", "What are Q1 sales?", "Sales were $500K", sql_used="SELECT * FROM orders LIMIT 1000")
    from app.reports.crud import list_reports
    reports = list_reports(db_session)
    report_id = reports[0].id

    exports_dir = str(tmp_path / "exports")
    tool = make_export_report_tool(db_session, exports_dir=exports_dir)
    tool(report_id)

    import os
    filepath = os.path.join(exports_dir, "q1_sales.md")
    with open(filepath, encoding="utf-8") as fh:
        content = fh.read()

    assert "# Q1 Sales" in content
    assert "What are Q1 sales?" in content
    assert "SELECT * FROM orders LIMIT 1000" in content
    assert "Sales were $500K" in content


def test_export_report_overwrites_existing_file(db_session, tmp_path):
    save_tool = make_save_report_tool(db_session)
    save_tool("My Report", "Question?", "First answer")
    from app.reports.crud import list_reports
    reports = list_reports(db_session)
    report_id = reports[0].id

    exports_dir = str(tmp_path / "exports")
    import os
    os.makedirs(exports_dir, exist_ok=True)
    filepath = os.path.join(exports_dir, "my_report.md")
    with open(filepath, "w") as fh:
        fh.write("old content")

    tool = make_export_report_tool(db_session, exports_dir=exports_dir)
    tool(report_id)

    with open(filepath, encoding="utf-8") as fh:
        content = fh.read()
    assert "old content" not in content
    assert "# My Report" in content


def test_export_report_no_sql(db_session, tmp_path):
    save_tool = make_save_report_tool(db_session)
    save_tool("RAG Hit Report", "Cached question?", "Cached answer")
    from app.reports.crud import list_reports
    reports = list_reports(db_session)
    report_id = reports[0].id

    exports_dir = str(tmp_path / "exports")
    tool = make_export_report_tool(db_session, exports_dir=exports_dir)
    tool(report_id)

    import os
    filepath = os.path.join(exports_dir, "rag_hit_report.md")
    with open(filepath, encoding="utf-8") as fh:
        content = fh.read()
    assert "RAG verbatim" in content
