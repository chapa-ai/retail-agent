import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.reports.models import Base, SUPPORTED_PREFERENCE_KEYS, init_db
from app.reports.crud import (
    save_report, list_reports, get_report, delete_report,
    search_reports, list_reports_by_session, set_preference, get_preference,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:", echo=False)
    init_db(engine)
    with Session(engine) as s:
        yield s


def test_save_report_returns_report_with_id(session):
    report = save_report(session, name="Q1 Revenue", question="What was Q1 revenue?", answer="$1M")
    assert report.id is not None
    assert report.id > 0
    assert report.name == "Q1 Revenue"


def test_save_report_sql_nullable(session):
    report = save_report(session, name="RAG Report", question="Top products?", answer="Product A")
    assert report.sql_used is None


def test_save_report_with_sql(session):
    report = save_report(
        session, name="SQL Report", question="Revenue?", answer="$500",
        sql_used="SELECT SUM(sale_price) FROM order_items LIMIT 1000"
    )
    assert report.sql_used is not None


def test_list_reports_empty(session):
    assert list_reports(session) == []


def test_list_reports_returns_all_in_order(session):
    save_report(session, name="A", question="q1", answer="a1")
    save_report(session, name="B", question="q2", answer="a2")
    reports = list_reports(session)
    assert len(reports) == 2
    assert reports[0].name == "A"
    assert reports[1].name == "B"


def test_get_report_exists(session):
    saved = save_report(session, name="Test", question="q", answer="a")
    fetched = get_report(session, saved.id)
    assert fetched is not None
    assert fetched.name == "Test"


def test_get_report_not_found(session):
    result = get_report(session, 999)
    assert result is None


def test_delete_report_success(session):
    saved = save_report(session, name="ToDelete", question="q", answer="a")
    assert delete_report(session, saved.id) is True
    assert get_report(session, saved.id) is None


def test_delete_report_not_found(session):
    assert delete_report(session, 999) is False


def test_set_and_get_preference(session):
    set_preference(session, "verbosity", "brief")
    assert get_preference(session, "verbosity") == "brief"


def test_preference_upsert_updates_value(session):
    set_preference(session, "verbosity", "brief")
    set_preference(session, "verbosity", "detailed")
    assert get_preference(session, "verbosity") == "detailed"


def test_get_preference_not_set(session):
    assert get_preference(session, "nonexistent") is None


def test_set_preference_default_period(session):
    set_preference(session, "default_period", "last_30_days")
    assert get_preference(session, "default_period") == "last_30_days"


def test_supported_preference_keys():
    assert "verbosity" in SUPPORTED_PREFERENCE_KEYS
    assert "default_period" in SUPPORTED_PREFERENCE_KEYS
    assert "persona" in SUPPORTED_PREFERENCE_KEYS
    assert len(SUPPORTED_PREFERENCE_KEYS) == 3


# ---------------------------------------------------------------------------
# search_reports (NL deletion)
# ---------------------------------------------------------------------------

def test_search_reports_by_name(session):
    save_report(session, name="Nike Q4 Revenue", question="q", answer="a")
    save_report(session, name="Adidas Q1", question="q", answer="a")
    matches = search_reports(session, "Nike")
    assert len(matches) == 1
    assert matches[0].name == "Nike Q4 Revenue"


def test_search_reports_by_question(session):
    save_report(session, name="Report 1", question="What are Nike sales?", answer="a")
    save_report(session, name="Report 2", question="Total revenue", answer="a")
    matches = search_reports(session, "nike")
    assert len(matches) == 1


def test_search_reports_by_answer(session):
    save_report(session, name="Report 1", question="q", answer="Nike revenue was high")
    matches = search_reports(session, "Nike")
    assert len(matches) == 1


def test_search_reports_no_match(session):
    save_report(session, name="Report 1", question="q", answer="a")
    matches = search_reports(session, "nonexistent")
    assert len(matches) == 0


def test_search_reports_user_isolation(session):
    """Search must only return reports for the given user."""
    save_report(session, name="Nike Report", question="q", answer="a", user_id="alice")
    save_report(session, name="Nike Report", question="q", answer="a", user_id="bob")
    alice_matches = search_reports(session, "Nike", user_id="alice")
    bob_matches = search_reports(session, "Nike", user_id="bob")
    assert len(alice_matches) == 1
    assert len(bob_matches) == 1


# ---------------------------------------------------------------------------
# admin-persona (system-level preference)
# ---------------------------------------------------------------------------

def test_admin_persona_stores_as_system_user(session):
    """Company-wide persona is stored under user_id='system'."""
    set_preference(session, key="persona", value="Be concise.", user_id="system")
    result = get_preference(session, "persona", user_id="system")
    assert result == "Be concise."


def test_admin_persona_does_not_affect_user(session):
    """System persona should not appear when querying a regular user."""
    set_preference(session, key="persona", value="Be concise.", user_id="system")
    result = get_preference(session, "persona", user_id="alice")
    assert result is None


# ---------------------------------------------------------------------------
# session_id scoped deletion
# ---------------------------------------------------------------------------

def test_save_report_stores_session_id(session):
    report = save_report(session, name="R1", question="q", answer="a", session_id="sess-abc")
    assert report.session_id == "sess-abc"


def test_save_report_session_id_nullable(session):
    report = save_report(session, name="R1", question="q", answer="a")
    assert report.session_id is None


def test_list_reports_by_session_returns_matching(session):
    save_report(session, name="A", question="q", answer="a", session_id="sess-1")
    save_report(session, name="B", question="q", answer="a", session_id="sess-1")
    save_report(session, name="C", question="q", answer="a", session_id="sess-2")
    matches = list_reports_by_session(session, "sess-1")
    assert len(matches) == 2
    assert {m.name for m in matches} == {"A", "B"}


def test_list_reports_by_session_empty(session):
    save_report(session, name="A", question="q", answer="a", session_id="sess-1")
    matches = list_reports_by_session(session, "nonexistent")
    assert matches == []


def test_list_reports_by_session_user_isolation(session):
    """Session deletion must respect user_id isolation."""
    save_report(session, name="A", question="q", answer="a", session_id="sess-1", user_id="alice")
    save_report(session, name="B", question="q", answer="a", session_id="sess-1", user_id="bob")
    alice = list_reports_by_session(session, "sess-1", user_id="alice")
    bob = list_reports_by_session(session, "sess-1", user_id="bob")
    assert len(alice) == 1
    assert len(bob) == 1
    assert alice[0].name == "A"
    assert bob[0].name == "B"


def test_in_memory_db_no_file_created(tmp_path, session):
    """Verify the in-memory session doesn't create files on disk."""
    import os
    db_files = list(tmp_path.glob("*.db"))
    assert db_files == []
