import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.bq.client import BigQueryClient, BQExecutionError
from app.bq.validator import validate_sql, SQLValidationError
from app.bq.masker import mask_pii, AllPIIError
from app.rag.retriever import query_golden_bucket, upsert_golden_bucket, GoldenBucketResult
from app.reports.crud import (
    save_report as crud_save_report,
    list_reports as crud_list_reports,
    get_report as crud_get_report,
    delete_report as crud_delete_report,
    set_preference as crud_set_preference,
    get_preference as crud_get_preference,
)
from app.reports.models import SUPPORTED_PREFERENCE_KEYS

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tool factory functions — inject dependencies via closures
# ---------------------------------------------------------------------------

def make_run_sql_tool(bq_client: BigQueryClient):
    """Create a run_sql tool bound to the given BigQuery client."""

    def run_sql(sql: str) -> dict:
        """Validate SQL, execute against BigQuery, and return PII-masked rows.

        Args:
            sql: LLM-generated SQL string to validate and execute.

        Returns:
            {"rows": list[dict], "row_count": int} with PII-masked rows.

        Raises:
            SQLValidationError: If SQL fails safety validation.
            AllPIIError: If all result columns are PII columns.
            BQExecutionError: If BigQuery execution fails.
        """
        # Step 1: validate (strips comments, checks SELECT-only, enforces LIMIT)
        safe_sql = validate_sql(sql)

        # Step 2: execute
        try:
            raw_rows = bq_client.run_query(safe_sql)
        except Exception as exc:
            raise BQExecutionError(f"BigQuery execution failed: {exc}") from exc

        # Step 3: mask PII — raises AllPIIError if all columns are PII
        masked = mask_pii(raw_rows)

        return {"rows": masked, "row_count": len(masked)}

    return run_sql


def make_query_golden_bucket_tool(chroma_client: Any, threshold: float = 0.90):
    """Create a golden bucket query tool bound to the given ChromaDB client."""

    def query_bucket(question: str) -> GoldenBucketResult:
        """Search the Golden Bucket for a similar past question.

        Args:
            question: The user's natural language question.

        Returns:
            GoldenBucketResult with hit, sql, report_summary, similarity.
        """
        return query_golden_bucket(question, chroma_client, threshold=threshold)

    return query_bucket


def make_save_report_tool(db_session: Session, user_id: str = "default"):
    """Create a save_report tool bound to the given SQLAlchemy session."""

    def save_report(
        name: str, question: str, answer: str,
        sql_used: Optional[str] = None, session_id: Optional[str] = None,
    ) -> str:
        """Save a query result as a named report.

        Args:
            name: User-supplied report name.
            question: Original natural language question.
            answer: Gemini-synthesized answer (PII-masked).
            sql_used: The SQL used (None for RAG-verbatim hits).
            session_id: CLI session UUID (for session-scoped deletion).

        Returns:
            Confirmation string.
        """
        try:
            report = crud_save_report(
                db_session, name=name, question=question, answer=answer,
                user_id=user_id, sql_used=sql_used, session_id=session_id,
            )
            return f"Report '{name}' saved with ID {report.id}."
        except Exception as exc:
            logger.error("Failed to save report: %s", exc)
            db_session.rollback()
            return "Could not save report. Please try again."

    return save_report


def make_list_reports_tool(db_session: Session, user_id: str = "default"):
    """Create a list_reports tool bound to the given SQLAlchemy session."""

    def list_reports() -> str:
        """List all saved reports.

        Returns:
            Formatted table of reports, or a message if none exist.
        """
        try:
            reports = crud_list_reports(db_session, user_id=user_id)
            if not reports:
                return "No saved reports yet."
            lines = ["ID  | Name                      | Question                                              | Date"]
            lines.append("-" * 90)
            for r in reports:
                q_excerpt = (r.question[:53] + "...") if len(r.question) > 56 else r.question
                date_str = r.created_at.strftime("%Y-%m-%d") if r.created_at else "N/A"
                lines.append(f"{r.id:<4}| {r.name:<26}| {q_excerpt:<54}| {date_str}")
            return "\n".join(lines)
        except Exception as exc:
            logger.error("Failed to list reports: %s", exc)
            return "Could not retrieve reports. Please try again."

    return list_reports


def make_view_report_tool(db_session: Session, user_id: str = "default"):
    """Create a view_report tool bound to the given SQLAlchemy session."""

    def view_report(report_id: int) -> str:
        """View a saved report by ID.

        Args:
            report_id: The integer ID of the report to view.

        Returns:
            Full report content, or error message if not found.
        """
        try:
            report = crud_get_report(db_session, report_id, user_id=user_id)
            if report is None:
                return f"Report {report_id} not found."
            date_str = report.created_at.strftime("%Y-%m-%d %H:%M UTC") if report.created_at else "N/A"
            parts = [
                f"=== Report: {report.name} (ID: {report.id}) ===",
                f"Date: {date_str}",
                f"Question: {report.question}",
                f"SQL: {report.sql_used or '(RAG verbatim — no SQL generated)'}",
                f"\nAnswer:\n{report.answer}",
            ]
            return "\n".join(parts)
        except Exception as exc:
            logger.error("Failed to view report %d: %s", report_id, exc)
            return f"Could not retrieve report {report_id}."

    return view_report


def make_delete_report_tool(db_session: Session, user_id: str = "default"):
    """Create a delete_report tool bound to the given SQLAlchemy session.

    NOTE: This tool sets pending_delete_id in the state dict.
    Actual deletion is gated behind LangGraph interrupt() in the confirm_delete node.
    """

    def delete_report(report_id: int) -> dict:
        """Initiate deletion of a report (requires interrupt() confirmation).

        Args:
            report_id: The integer ID of the report to delete.

        Returns:
            State update dict with pending_delete_id set, or answer set for not-found case.
        """
        try:
            report = crud_get_report(db_session, report_id, user_id=user_id)
            if report is None:
                return {"answer": f"Report {report_id} not found.", "status": "failed"}
            # Set pending_delete_id — the graph routes to confirm_delete node
            return {
                "pending_delete_id": report_id,
                "answer": f"Delete report '{report.name}' (ID: {report_id})? Type YES to confirm, or anything else to cancel.",
            }
        except Exception as exc:
            logger.error("Failed to initiate delete for report %d: %s", report_id, exc)
            return {"answer": f"Could not retrieve report {report_id}.", "status": "failed"}

    return delete_report


def make_execute_delete_tool(db_session: Session, user_id: str = "default"):
    """Execute confirmed deletion after interrupt() confirmation."""

    def execute_delete(report_id: int) -> str:
        """Delete a report after confirmed=True.

        Args:
            report_id: The integer ID of the report to delete.

        Returns:
            Confirmation or error string.
        """
        try:
            success = crud_delete_report(db_session, report_id, user_id=user_id)
            if success:
                return f"Report {report_id} deleted."
            return f"Report {report_id} not found."
        except Exception as exc:
            logger.error("Failed to delete report %d: %s", report_id, exc)
            return f"Could not delete report {report_id}."

    return execute_delete


def make_set_preference_tool(db_session: Session, user_id: str = "default"):
    """Create a set_preference tool bound to the given SQLAlchemy session."""

    def set_preference(key: str, value: str) -> str:
        """Set a user preference.

        Args:
            key: Preference key (must be in SUPPORTED_PREFERENCE_KEYS).
            value: Preference value.

        Returns:
            Confirmation or error string.
        """
        if key not in SUPPORTED_PREFERENCE_KEYS:
            return f"Unknown preference key '{key}'. Valid keys: {', '.join(sorted(SUPPORTED_PREFERENCE_KEYS))}."
        try:
            crud_set_preference(db_session, key=key, value=value, user_id=user_id)
            return f"Preference '{key}' set to '{value}'."
        except Exception as exc:
            logger.error("Failed to set preference %s: %s", key, exc)
            return "Could not save preference. Please try again."

    return set_preference


def make_export_report_tool(db_session: Session, user_id: str = "default", exports_dir: str = "exports"):
    """Create an export_report tool bound to the given SQLAlchemy session."""

    def export_report(report_id: int) -> str:
        """Export a saved report as a Markdown file.

        Args:
            report_id: The integer ID of the report to export.

        Returns:
            Confirmation string with the file path, or error message.
        """
        try:
            report = crud_get_report(db_session, report_id, user_id=user_id)
            if report is None:
                return f"Report {report_id} not found."

            import os
            import re

            os.makedirs(exports_dir, exist_ok=True)

            # Sanitise report name → safe filename (spaces → underscores, strip non-alphanumeric)
            safe_name = re.sub(r"[^\w\s-]", "", report.name).strip()
            safe_name = re.sub(r"[\s]+", "_", safe_name).lower()
            safe_name = safe_name.strip("_") or f"report_{report_id}"
            filename = f"{safe_name}.md"
            filepath = os.path.join(exports_dir, filename)

            date_str = report.created_at.strftime("%Y-%m-%d %H:%M UTC") if report.created_at else "N/A"
            sql_block = report.sql_used or "(RAG verbatim — no SQL generated)"

            md_content = (
                f"# {report.name}\n\n"
                f"**Date:** {date_str}\n\n"
                f"**Question:** {report.question}\n\n"
                f"## SQL\n\n"
                f"```sql\n{sql_block}\n```\n\n"
                f"## Answer\n\n"
                f"{report.answer}\n"
            )

            with open(filepath, "w", encoding="utf-8") as fh:
                fh.write(md_content)

            return f"Report exported to {filepath}"
        except Exception as exc:
            logger.error("Failed to export report %d: %s", report_id, exc)
            return f"Could not export report {report_id}."

    return export_report


def make_get_preferences_tool(db_session: Session, user_id: str = "default"):
    """Create a get_preferences tool bound to the given SQLAlchemy session."""

    def get_preferences() -> str:
        """Display all current user preferences.

        Returns:
            Formatted preferences string.
        """
        try:
            lines = []
            for key in sorted(SUPPORTED_PREFERENCE_KEYS):
                value = crud_get_preference(db_session, key, user_id=user_id)
                display = value if value is not None else "(not set)"
                lines.append(f"  {key}: {display}")
            if not lines:
                return "No preferences set."
            return "Current preferences:\n" + "\n".join(lines)
        except Exception as exc:
            logger.error("Failed to get preferences: %s", exc)
            return "Could not retrieve preferences."

    return get_preferences
