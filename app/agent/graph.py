import json
import logging
import re
import time
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import StateGraph, END, START
from langgraph.types import interrupt

from app.agent.state import AgentState
from app.agent.prompts import (
    SCHEMA_CONTEXT,
    SQL_GENERATION_PROMPT,
    SQL_RETRY_PROMPT,
    SYNTHESIS_PROMPT,
    TONE_BY_VERBOSITY,
    DEFAULT_TONE,
    OUT_OF_SCOPE_KEYWORDS,
    OUT_OF_SCOPE_RESPONSE,
    ALL_PII_RESPONSE,
)
from app.bq.client import BigQueryClient
from app.bq.validator import validate_sql, SQLValidationError
from app.bq.masker import mask_pii, AllPIIError
from app.rag.retriever import query_golden_bucket, upsert_golden_bucket
from app.observability.logger import log_session

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Settings — loaded lazily so tests without a real .env still work
# ---------------------------------------------------------------------------

def _get_settings():
    """Return app settings, falling back to safe defaults when .env is absent."""
    try:
        from app.config import settings
        return settings
    except Exception:
        import types
        s = types.SimpleNamespace()
        s.rag_similarity_threshold = 0.90
        s.log_dir = "logs"
        s.sql_max_retries = 2
        return s


MAX_SQL_RETRIES = _get_settings().sql_max_retries


# ---------------------------------------------------------------------------
# Node implementations
# ---------------------------------------------------------------------------

def node_rag_lookup(state: AgentState, **kwargs) -> dict:
    """Detect out-of-scope questions; otherwise query the Golden Bucket cache."""
    question: str = state.get("question", "")
    chroma_client = kwargs.get("chroma_client")

    # Out-of-scope detection — word-boundary check against keyword set
    q_lower = question.lower()
    for kw in OUT_OF_SCOPE_KEYWORDS:
        if re.search(r"\b" + re.escape(kw) + r"\b", q_lower):
            logger.info("Out-of-scope question detected: %r", kw)
            return {
                "status": "out_of_scope",
                "answer": OUT_OF_SCOPE_RESPONSE,
                "rag_hit": False,
                "rag_result": None,
            }

    if chroma_client is None:
        return {"rag_hit": False, "rag_result": None}

    settings = _get_settings()
    result = query_golden_bucket(
        question,
        chroma_client,
        threshold=settings.rag_similarity_threshold,
    )

    if result["hit"]:
        logger.info("RAG hit (similarity=%.3f)", result["similarity"])
        return {
            "rag_hit": True,
            "rag_result": result,
            "sql_generated": result["sql"],
        }

    logger.info("RAG miss (similarity=%.3f)", result["similarity"])
    return {"rag_hit": False, "rag_result": result}


def node_generate_sql(state: AgentState, **kwargs) -> dict:
    """Generate or regenerate SQL using the Gemini LLM."""
    gemini_client = kwargs.get("gemini_client")
    question: str = state.get("question", "")
    attempts: int = state.get("sql_attempts", 0)
    previous_sql: str | None = state.get("sql_generated")
    bq_error: str | None = state.get("bq_error")

    if attempts > 0 and previous_sql and bq_error:
        # Retry path: inject the error context
        prompt = SQL_RETRY_PROMPT.format(
            schema=SCHEMA_CONTEXT,
            question=question,
            attempt=attempts,
            previous_sql=previous_sql,
            error_message=bq_error,
        )
        logger.info("Generating SQL (retry attempt %d)", attempts + 1)
    else:
        prompt = SQL_GENERATION_PROMPT.format(
            schema=SCHEMA_CONTEXT,
            question=question,
        )
        logger.info("Generating SQL (initial attempt)")

    try:
        sql_raw: str = gemini_client.invoke_llm(prompt)
    except Exception as exc:
        logger.error("LLM call failed in generate_sql: %s", exc)
        return {
            "sql_generated": None,
            "sql_attempts": attempts + 1,
            "status": "failed",
            "bq_error": f"LLM unavailable: {exc}",
            "answer": f"I couldn't generate a query — the language model is currently unavailable. Please try again shortly.",
        }

    sql = sql_raw.strip()
    # Strip markdown code fences some LLMs emit (``` or ```sql ... ```)
    sql = re.sub(r"^```(?:sql)?\s*", "", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\s*```$", "", sql).strip()

    return {
        "sql_generated": sql,
        "sql_attempts": attempts + 1,
        # Clear the previous error so it isn't stale on the next node
        "bq_error": None,
    }


def node_validate_sql(state: AgentState, **kwargs) -> dict:
    """Validate the generated SQL for safety and structure."""
    sql: str | None = state.get("sql_generated")

    if not sql:
        attempts = state.get("sql_attempts", 0)
        error_msg = "No SQL was generated."
        result = {"status": "failed", "bq_error": error_msg}
        # Set a user-facing message on final attempt, but don't overwrite
        # an answer already set by the upstream node (e.g. LLM failure message)
        if attempts >= MAX_SQL_RETRIES and not state.get("answer"):
            result["answer"] = f"I couldn't build a valid query after {attempts} attempts. Last error: {error_msg}"
        return result

    try:
        validated = validate_sql(sql)
        logger.debug("SQL validated OK")
        # Clear any failure status left from a previous retry attempt
        return {"sql_generated": validated, "status": "success"}
    except SQLValidationError as exc:
        error_msg = str(exc)
        logger.warning("SQL validation failed: %s", error_msg)
        attempts = state.get("sql_attempts", 0)
        result = {"status": "failed", "bq_error": error_msg}
        if attempts >= MAX_SQL_RETRIES:
            result["answer"] = f"I couldn't build a valid query after {attempts} attempts. Last error: {error_msg}"
        return result


def node_execute_query(state: AgentState, **kwargs) -> dict:
    """Execute the validated SQL against BigQuery."""
    bq_client: BigQueryClient = kwargs["bq_client"]
    sql: str = state["sql_generated"]

    # Extract referenced table names from FROM / JOIN clauses
    table_pattern = re.compile(
        r"\b(?:FROM|JOIN)\s+`?[\w.]*?(\w+)`?",
        re.IGNORECASE,
    )
    tables_found = table_pattern.findall(sql)
    tables_used = ", ".join(dict.fromkeys(t.lower() for t in tables_found)) or "unknown"

    try:
        rows = bq_client.run_query(sql)
        logger.info("BQ query returned %d rows", len(rows))
        return {
            "bq_result": rows,
            "tables_used": tables_used,
            "bq_error": None,
            # Clear any failure status left from a previous retry attempt
            "status": "success",
        }
    except Exception as exc:
        error_msg = str(exc)
        logger.warning("BQ execution failed: %s", error_msg)
        attempts = state.get("sql_attempts", 0)
        result = {
            "status": "failed",
            "bq_error": error_msg,
            "tables_used": tables_used,
        }
        if attempts >= MAX_SQL_RETRIES:
            result["answer"] = f"I couldn't execute the query after {attempts} attempts. Last error: {error_msg}"
        return result


def node_mask_pii(state: AgentState, **kwargs) -> dict:
    """Strip PII columns from BigQuery rows before they reach the LLM."""
    rows: list[dict] = state.get("bq_result") or []

    try:
        masked = mask_pii(rows)
        return {"masked_result": masked}
    except AllPIIError as exc:
        logger.warning("All-PII result: %s", exc)
        return {
            "answer": ALL_PII_RESPONSE,
            "status": "out_of_scope",
        }


def node_synthesize_answer(state: AgentState, **kwargs) -> dict:
    """Ask Gemini to turn the masked query result into a plain-text answer."""
    gemini_client = kwargs.get("gemini_client")
    db_session = kwargs.get("db_session")
    user_id: str = kwargs.get("user_id", "default")
    question: str = state.get("question", "")
    masked_result: list[dict] = state.get("masked_result") or []

    # Tone resolution (highest priority first):
    # 1. Per-user persona  2. Per-user verbosity  3. Company-wide persona  4. DEFAULT_TONE
    tone = DEFAULT_TONE
    if db_session is not None:
        from app.reports.crud import get_preference
        persona = get_preference(db_session, "persona", user_id=user_id)
        if persona:
            tone = persona
        else:
            verbosity = get_preference(db_session, "verbosity", user_id=user_id)
            if verbosity:
                tone = TONE_BY_VERBOSITY.get(verbosity, DEFAULT_TONE)
            else:
                # Fall back to company-wide persona set by /admin-persona
                system_persona = get_preference(db_session, "persona", user_id="system")
                if system_persona:
                    tone = system_persona

    data_json = json.dumps(masked_result, default=str, indent=2)
    prompt = SYNTHESIS_PROMPT.format(question=question, data=data_json, tone=tone)

    try:
        answer: str = gemini_client.invoke_llm(prompt)
    except Exception as exc:
        logger.error("LLM call failed in synthesize_answer: %s", exc)
        return {
            "answer": "I retrieved the data but couldn't generate a summary — the language model is currently unavailable. Please try again shortly.",
            "status": "failed",
        }

    logger.info("Answer synthesized (%d chars)", len(answer))
    return {"answer": answer.strip(), "status": "success"}


def node_save_to_chromadb(state: AgentState, **kwargs) -> dict:
    """Persist a successful Q→SQL→Answer trio to the Golden Bucket (non-fatal)."""
    chroma_client = kwargs.get("chroma_client")

    if state.get("status") != "success" or chroma_client is None:
        return {}

    question: str = state.get("question", "")
    sql: str | None = state.get("sql_generated")
    answer: str | None = state.get("answer", "")
    tables_used: str = state.get("tables_used") or "unknown"

    if not sql:
        return {}

    try:
        upsert_golden_bucket(
            question=question,
            sql=sql,
            report_summary=answer or "",
            tables_used=tables_used,
            chroma_client=chroma_client,
        )
        logger.info("Upserted to Golden Bucket")
    except Exception as exc:
        logger.warning("ChromaDB upsert failed (non-fatal): %s", exc)

    return {}


def node_handle_command(state: AgentState, **kwargs) -> dict:
    """Dispatch slash commands to the appropriate tool factory."""
    db_session = kwargs.get("db_session")
    user_id: str = kwargs.get("user_id", "default")
    command: str = state.get("command") or ""
    confirmed: bool = state.get("confirmed", False)
    pending_delete_id: int | None = state.get("pending_delete_id")

    from app.agent.tools import (
        make_save_report_tool,
        make_list_reports_tool,
        make_view_report_tool,
        make_delete_report_tool,
        make_execute_delete_tool,
        make_set_preference_tool,
        make_get_preferences_tool,
        make_export_report_tool,
    )

    pending_delete_ids: list[int] | None = state.get("pending_delete_ids")

    # Confirmed multi-delete (NL search result)
    if confirmed and pending_delete_ids:
        execute_delete = make_execute_delete_tool(db_session, user_id=user_id)
        results = [execute_delete(rid) for rid in pending_delete_ids]
        return {
            "answer": "\n".join(results),
            "status": "success",
            "pending_delete_ids": None,
            "confirmed": False,
        }

    # Confirmed single delete
    if confirmed and pending_delete_id is not None:
        execute_delete = make_execute_delete_tool(db_session, user_id=user_id)
        answer = execute_delete(pending_delete_id)
        return {
            "answer": answer,
            "status": "success",
            "pending_delete_id": None,
            "confirmed": False,
        }

    cmd = command.strip()

    # /save <name>
    if cmd.lower() == "/save" or (cmd.lower().startswith("/save") and not cmd.lower().startswith("/save ")):
        return {"answer": "Usage: /save <report_name>", "status": "failed"}

    if cmd.lower().startswith("/save "):
        name = cmd[6:].strip()
        if not name:
            return {"answer": "Usage: /save <report_name>", "status": "failed"}
        save_report = make_save_report_tool(db_session, user_id=user_id)
        answer = save_report(
            name=name,
            question=state.get("question", ""),
            answer=state.get("answer", ""),
            sql_used=state.get("sql_generated"),
            session_id=state.get("session_id"),
        )
        return {"answer": answer, "status": "success"}

    # /list
    if cmd.lower() == "/list":
        list_reports = make_list_reports_tool(db_session, user_id=user_id)
        return {"answer": list_reports(), "status": "success"}

    # /view <id>
    if cmd.lower().startswith("/view "):
        try:
            report_id = int(cmd[6:].strip())
        except ValueError:
            return {"answer": "Usage: /view <id>", "status": "failed"}
        view_report = make_view_report_tool(db_session, user_id=user_id)
        return {"answer": view_report(report_id), "status": "success"}

    # /delete-session — delete all reports created in this conversation
    if cmd.lower() == "/delete-session":
        from app.reports.crud import list_reports_by_session
        session_id = state.get("session_id")
        if not session_id:
            return {"answer": "No session ID available.", "status": "failed"}
        matches = list_reports_by_session(db_session, session_id, user_id=user_id)
        if not matches:
            return {"answer": "No reports were saved in this conversation.", "status": "failed"}
        lines = [f"Found {len(matches)} report(s) from this conversation:"]
        for r in matches:
            excerpt = r.question[:60] + ("..." if len(r.question) > 60 else "")
            lines.append(f"  [{r.id}] {r.name} — {excerpt}")
        lines.append("\nType YES to delete all, or anything else to cancel.")
        return {
            "pending_delete_ids": [r.id for r in matches],
            "answer": "\n".join(lines),
        }

    # /delete <id|text>
    if cmd.lower().startswith("/delete "):
        arg = cmd[8:].strip()
        try:
            # Numeric ID → single delete (existing path)
            report_id = int(arg)
            delete_report = make_delete_report_tool(db_session, user_id=user_id)
            result = delete_report(report_id)
            return result  # may contain pending_delete_id
        except ValueError:
            # Natural-language deletion: search by text
            from app.reports.crud import search_reports
            matches = search_reports(db_session, arg, user_id=user_id)
            if not matches:
                return {"answer": f"No reports found matching '{arg}'.", "status": "failed"}
            lines = [f"Found {len(matches)} report(s) matching '{arg}':"]
            for r in matches:
                excerpt = r.question[:60] + ("..." if len(r.question) > 60 else "")
                lines.append(f"  [{r.id}] {r.name} — {excerpt}")
            lines.append("\nType YES to delete all, or anything else to cancel.")
            return {
                "pending_delete_ids": [r.id for r in matches],
                "answer": "\n".join(lines),
            }

    # /admin-persona <text>  — set company-wide default tone (all users)
    if cmd.lower().startswith("/admin-persona "):
        text = cmd[15:].strip()
        if not text:
            return {"answer": "Usage: /admin-persona <tone instruction>", "status": "failed"}
        from app.reports.crud import set_preference as _set_pref
        _set_pref(db_session, key="persona", value=text, user_id="system")
        return {"answer": f"Company-wide persona updated: '{text}'", "status": "success"}

    # /set <key> <value>
    if cmd.lower().startswith("/set "):
        parts = cmd[5:].strip().split(maxsplit=1)
        if len(parts) != 2:
            return {"answer": "Usage: /set <key> <value>", "status": "failed"}
        key, value = parts
        set_pref = make_set_preference_tool(db_session, user_id=user_id)
        return {"answer": set_pref(key, value), "status": "success"}

    # /prefs
    if cmd.lower() == "/prefs":
        get_prefs = make_get_preferences_tool(db_session, user_id=user_id)
        return {"answer": get_prefs(), "status": "success"}

    # /export <id>
    if cmd.lower().startswith("/export "):
        try:
            report_id = int(cmd[8:].strip())
        except ValueError:
            return {"answer": "Usage: /export <id>", "status": "failed"}
        export_report = make_export_report_tool(db_session, user_id=user_id)
        answer = export_report(report_id)
        status = "success" if answer.startswith("Report exported") else "failed"
        return {"answer": answer, "status": status}

    return {
        "answer": (
            f"Unknown command: {cmd!r}. "
            "Try /save, /list, /view, /delete, /export, /set, /prefs, or /admin-persona."
        ),
        "status": "failed",
    }


def node_confirm_delete(state: AgentState, **kwargs) -> dict:
    """Interrupt node: pauses graph execution for human deletion confirmation.

    Handles both single-ID (/delete 5) and multi-ID (NL search result) deletions.
    The graph pauses here. The CLI collects user input and resumes with
    graph.invoke(Command(resume=user_input), config=...).

    The resume value is inspected: exactly "YES" (case-sensitive) → confirmed=True.
    Anything else → confirmed=False, status="cancelled".
    """
    pending_id = state.get("pending_delete_id")
    pending_ids = state.get("pending_delete_ids")

    if pending_ids:
        prompt_text = (
            f"Delete {len(pending_ids)} report(s) (IDs: {pending_ids})? "
            "Type YES to confirm, or anything else to cancel: "
        )
    else:
        prompt_text = (
            f"Delete report (ID: {pending_id})? "
            "Type YES to confirm, or anything else to cancel: "
        )

    user_response = interrupt({"prompt": prompt_text})

    if isinstance(user_response, str) and user_response.strip() == "YES":
        return {"confirmed": True}
    else:
        return {
            "confirmed": False,
            "pending_delete_id": None,
            "pending_delete_ids": None,
            "answer": "Deletion cancelled.",
            "status": "cancelled",
        }


def node_log_session(state: AgentState, **kwargs) -> dict:
    """Write a JSONL log entry for the completed agent cycle."""
    settings = _get_settings()

    start_time: float = state.get("start_time") or time.monotonic()
    latency_ms = int((time.monotonic() - start_time) * 1000)

    bq_result = state.get("bq_result")
    bq_rows = len(bq_result) if bq_result is not None else None

    # retry_count is sql_attempts minus 1 (first attempt isn't a retry),
    # clamped to 0 to avoid negative values when no SQL was generated.
    sql_attempts: int = state.get("sql_attempts", 0)
    retry_count = max(0, sql_attempts - 1)

    try:
        log_session(
            session_id=state.get("session_id", "unknown"),
            question=state.get("question") or state.get("command") or "",
            rag_hit=state.get("rag_hit", False),
            sql_generated=state.get("sql_generated"),
            retry_count=retry_count,
            bq_rows_returned=bq_rows,
            latency_ms=latency_ms,
            status=state.get("status", "unknown"),
            log_dir=settings.log_dir,
        )
    except Exception as exc:
        logger.warning("log_session failed (non-fatal): %s", exc)

    return {}


# ---------------------------------------------------------------------------
# Conditional routing functions
# ---------------------------------------------------------------------------

def route_entry(state: AgentState) -> str:
    """Route to handle_command for slash commands, rag_lookup for questions."""
    command = state.get("command")
    if command and command.startswith("/"):
        return "handle_command"
    return "rag_lookup"


def route_after_rag(state: AgentState) -> str:
    """After rag_lookup: out-of-scope → log_session, hit → execute_query, miss → generate_sql."""
    if state.get("status") == "out_of_scope":
        return "log_session"
    if state.get("rag_hit"):
        return "execute_query"
    return "generate_sql"


def route_after_validate(state: AgentState) -> str:
    """After validate_sql: retry if attempts < MAX, else fail."""
    attempts = state.get("sql_attempts", 0)
    if state.get("status") == "failed":
        if attempts < MAX_SQL_RETRIES:
            return "generate_sql"
        return "log_session"
    return "execute_query"


def route_after_execute(state: AgentState) -> str:
    """After execute_query: retry on BQ error if attempts < MAX, else proceed or fail."""
    attempts = state.get("sql_attempts", 0)
    if state.get("status") == "failed":
        if attempts < MAX_SQL_RETRIES:
            return "generate_sql"
        return "log_session"
    return "mask_pii"


def route_after_mask(state: AgentState) -> str:
    """After mask_pii: if all columns were PII, skip synthesis and log directly."""
    if state.get("status") == "out_of_scope":
        return "log_session"
    return "synthesize_answer"


def route_after_command(state: AgentState) -> str:
    """After handle_command: deletion needs confirmation, everything else logs."""
    if state.get("pending_delete_id") is not None or state.get("pending_delete_ids"):
        return "confirm_delete"
    return "log_session"


def route_after_confirm(state: AgentState) -> str:
    """After confirm_delete: execute delete if confirmed, else cancel."""
    if state.get("confirmed"):
        return "handle_command"
    return "log_session"


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------

def build_graph(
    bq_client: BigQueryClient,
    chroma_client: Any = None,
    db_session: Any = None,
    gemini_client: Any = None,
    user_id: str = "default",
) -> Any:
    """Build and compile the LangGraph StateGraph.

    Args:
        bq_client: BigQuery client (MockBigQueryClient or RealBigQueryClient).
        chroma_client: ChromaDB client instance.
        db_session: SQLAlchemy Session for SQLite.
        gemini_client: GeminiClient instance for LLM calls.

    Returns:
        A compiled LangGraph graph.
    """
    # Bind dependencies into each node via closures so LangGraph receives
    # plain callables with the signature (state: AgentState) -> dict.

    def _rag_lookup(state: AgentState) -> dict:
        return node_rag_lookup(state, chroma_client=chroma_client)

    def _generate_sql(state: AgentState) -> dict:
        return node_generate_sql(state, gemini_client=gemini_client)

    def _validate_sql(state: AgentState) -> dict:
        return node_validate_sql(state)

    def _execute_query(state: AgentState) -> dict:
        return node_execute_query(state, bq_client=bq_client)

    def _mask_pii(state: AgentState) -> dict:
        return node_mask_pii(state)

    def _synthesize_answer(state: AgentState) -> dict:
        return node_synthesize_answer(state, gemini_client=gemini_client, db_session=db_session, user_id=user_id)

    def _save_to_chromadb(state: AgentState) -> dict:
        return node_save_to_chromadb(state, chroma_client=chroma_client)

    def _handle_command(state: AgentState) -> dict:
        return node_handle_command(state, db_session=db_session, user_id=user_id)

    def _confirm_delete(state: AgentState) -> dict:
        return node_confirm_delete(state)

    def _log_session(state: AgentState) -> dict:
        return node_log_session(state)

    graph = StateGraph(AgentState)

    # Register all nodes
    graph.add_node("rag_lookup", _rag_lookup)
    graph.add_node("generate_sql", _generate_sql)
    graph.add_node("validate_sql", _validate_sql)
    graph.add_node("execute_query", _execute_query)
    graph.add_node("mask_pii", _mask_pii)
    graph.add_node("synthesize_answer", _synthesize_answer)
    graph.add_node("save_to_chromadb", _save_to_chromadb)
    graph.add_node("handle_command", _handle_command)
    graph.add_node("confirm_delete", _confirm_delete)
    graph.add_node("log_session", _log_session)

    # Entry point routing
    graph.add_conditional_edges(START, route_entry, {
        "rag_lookup": "rag_lookup",
        "handle_command": "handle_command",
    })

    # Question path
    graph.add_conditional_edges("rag_lookup", route_after_rag, {
        "out_of_scope": "log_session",  # wait — handled via status
        "log_session": "log_session",
        "execute_query": "execute_query",
        "generate_sql": "generate_sql",
    })
    graph.add_edge("generate_sql", "validate_sql")
    graph.add_conditional_edges("validate_sql", route_after_validate, {
        "generate_sql": "generate_sql",
        "execute_query": "execute_query",
        "log_session": "log_session",
    })
    graph.add_conditional_edges("execute_query", route_after_execute, {
        "generate_sql": "generate_sql",
        "mask_pii": "mask_pii",
        "log_session": "log_session",
    })
    graph.add_conditional_edges("mask_pii", route_after_mask, {
        "synthesize_answer": "synthesize_answer",
        "log_session": "log_session",
    })
    graph.add_edge("synthesize_answer", "save_to_chromadb")
    graph.add_edge("save_to_chromadb", "log_session")
    graph.add_edge("log_session", END)

    # Command path
    graph.add_conditional_edges("handle_command", route_after_command, {
        "confirm_delete": "confirm_delete",
        "log_session": "log_session",
    })
    graph.add_conditional_edges("confirm_delete", route_after_confirm, {
        "handle_command": "handle_command",
        "log_session": "log_session",
    })

    checkpointer = MemorySaver()
    return graph.compile(checkpointer=checkpointer)
