from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.reports.models import SavedReport, UserPreference, SUPPORTED_PREFERENCE_KEYS


def save_report(
    session: Session,
    name: str,
    question: str,
    answer: str,
    user_id: str = "default",
    sql_used: Optional[str] = None,
    session_id: Optional[str] = None,
) -> SavedReport:
    """Save a new report. Returns the saved SavedReport with its assigned id."""
    report = SavedReport(
        user_id=user_id,
        session_id=session_id,
        name=name,
        question=question,
        sql_used=sql_used,
        answer=answer,
        created_at=datetime.utcnow(),
    )
    session.add(report)
    session.commit()
    session.refresh(report)
    return report


def list_reports(session: Session, user_id: str = "default") -> list[SavedReport]:
    """Return all saved reports for the given user, ordered by id."""
    return (
        session.query(SavedReport)
        .filter(SavedReport.user_id == user_id)
        .order_by(SavedReport.id)
        .all()
    )


def get_report(session: Session, report_id: int, user_id: str = "default") -> Optional[SavedReport]:
    """Return a report by id that belongs to user_id, or None if not found/unauthorized."""
    return (
        session.query(SavedReport)
        .filter(SavedReport.id == report_id, SavedReport.user_id == user_id)
        .first()
    )


def search_reports(session: Session, query: str, user_id: str = "default") -> list[SavedReport]:
    """Full-text search reports by name, question, or answer (case-insensitive substring)."""
    q = query.lower()
    return [
        r for r in list_reports(session, user_id=user_id)
        if q in r.name.lower() or q in r.question.lower() or q in r.answer.lower()
    ]


def delete_report(session: Session, report_id: int, user_id: str = "default") -> bool:
    """Delete a report owned by user_id. Returns True on success, False if not found."""
    report = get_report(session, report_id, user_id=user_id)
    if report is None:
        return False
    session.delete(report)
    session.commit()
    return True


def list_reports_by_session(
    session: Session, session_id: str, user_id: str = "default",
) -> list[SavedReport]:
    """Return all reports created in a given CLI session."""
    return (
        session.query(SavedReport)
        .filter(SavedReport.user_id == user_id, SavedReport.session_id == session_id)
        .order_by(SavedReport.id)
        .all()
    )


def set_preference(session: Session, key: str, value: str, user_id: str = "default") -> None:
    """Upsert a user preference scoped to user_id."""
    pref = (
        session.query(UserPreference)
        .filter(UserPreference.user_id == user_id, UserPreference.key == key)
        .first()
    )
    if pref is None:
        pref = UserPreference(user_id=user_id, key=key, value=value, updated_at=datetime.utcnow())
        session.add(pref)
    else:
        pref.value = value
        pref.updated_at = datetime.utcnow()
    session.commit()


def get_preference(session: Session, key: str, user_id: str = "default") -> Optional[str]:
    """Return preference value for key scoped to user_id, or None if not set."""
    pref = (
        session.query(UserPreference)
        .filter(UserPreference.user_id == user_id, UserPreference.key == key)
        .first()
    )
    return pref.value if pref is not None else None


def list_preferences(session: Session, user_id: str = "default") -> dict[str, str]:
    """Return all preferences for user_id as a dict."""
    prefs = session.query(UserPreference).filter(UserPreference.user_id == user_id).all()
    return {p.key: p.value for p in prefs}
