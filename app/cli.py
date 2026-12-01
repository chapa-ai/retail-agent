"""CLI entry point for the Retail Data Analysis Agent.

Usage:
    retail-agent          # start interactive session
    python -m app.cli     # same, via module

Slash commands:
    /save <name>          Save the last answer as a named report
    /list                 List all saved reports
    /view <id>            View a saved report by ID
    /export <id>          Export a saved report as a Markdown file
    /delete <id|text>     Delete a report by ID or search text (requires YES confirmation)
    /delete-session       Delete all reports saved in this conversation
    /set <key> <value>    Set a user preference
    /prefs                Show all preferences
    /help or /?           Show this help text
    /quit or /exit        Exit the agent
"""

import os
import sys
import time
import uuid
import logging

from rich.console import Console
from rich.panel import Panel
from rich.markdown import Markdown
from rich.prompt import Prompt

from langgraph.types import Command

from app.bq.client import RealBigQueryClient
from app.reports.models import init_db, get_engine
from app.llm.gemini import GeminiClient
from app.agent.graph import build_graph

logger = logging.getLogger(__name__)

console = Console()

HELP_TEXT = """\
[bold]Retail Data Analysis Agent[/bold]

Type a natural-language question about sales, customers, or products.

[bold]Commands:[/bold]
  /save [i]<name>[/i]        Save the last answer as a named report
  /list                 List all saved reports
  /view [i]<id>[/i]          View a saved report by ID
  /export [i]<id>[/i]        Export a saved report as a Markdown file
  /delete [i]<id|text>[/i]    Delete a report by ID or search text (requires YES)
  /delete-session       Delete all reports from this conversation
  /set [i]<key> <value>[/i]  Set a preference (default_period, verbosity)
  /prefs                Show all preferences
  /help or /?           Show this help
  /quit or /exit        Exit
"""

WELCOME = """\
[bold green]Retail Data Analysis Agent[/bold green]
[dim]Ask me anything about sales, orders, customers, or products.[/dim]
[dim]Type [bold]/help[/bold] for commands, [bold]/quit[/bold] to exit.[/dim]
"""


def _is_exit_command(text: str) -> bool:
    return text.strip().lower() in {"/quit", "/exit"}


def _is_help_command(text: str) -> bool:
    return text.strip().lower() in {"/help", "/?"}


def _is_slash_command(text: str) -> bool:
    return text.strip().startswith("/")


def _display_answer(answer: str) -> None:
    """Render the agent's answer. Markdown if it looks like structured text."""
    if any(marker in answer for marker in ("#", "**", "- ", "\n\n")):
        console.print(Panel(Markdown(answer), border_style="green"))
    else:
        console.print(Panel(answer, border_style="green"))


_SESSION_DELETE_PATTERNS = [
    "delete all reports we made in this conversation",
    "delete all reports from this conversation",
    "delete all reports in this session",
    "delete all the reports we made in this conversation",
    "delete all the reports from this conversation",
    "удали все отчёты из этого разговора",
    "удали все отчеты из этого разговора",
]


def _detect_session_delete(text: str) -> bool:
    """Detect natural-language requests to delete all session reports."""
    t = text.lower().strip().rstrip(".!?")
    return any(p in t for p in _SESSION_DELETE_PATTERNS)


def _build_initial_state(text: str, session_id: str, last_question: str, last_answer: str, last_sql) -> dict:
    is_command = _is_slash_command(text)
    # Natural-language session deletion → rewrite as /delete-session command
    if not is_command and _detect_session_delete(text):
        is_command = True
        text = "/delete-session"
    return {
        "messages": [],
        "session_id": session_id,
        "start_time": time.monotonic(),
        "question": last_question if is_command else text,
        "command": text if is_command else None,
        "rag_hit": False,
        "rag_result": None,
        "sql_generated": last_sql if is_command else None,
        "sql_attempts": 0,
        "bq_result": None,
        "masked_result": None,
        "answer": last_answer if is_command else None,
        "tables_used": None,
        "pending_delete_id": None,
        "pending_delete_ids": None,
        "confirmed": False,
        "status": "pending",
        "bq_error": None,
    }


def _extract_interrupt_prompt(result: dict) -> str | None:
    """Return the interrupt prompt string if the graph paused, else None."""
    if "__interrupt__" not in result:
        return None
    payload = result["__interrupt__"]
    default = "Confirm? (YES to confirm, anything else to cancel): "
    if payload:
        p = payload[0]
        if hasattr(p, "value") and isinstance(p.value, dict):
            return p.value.get("prompt", default)
    return default


def _run_once(
    graph,
    config: dict,
    text: str,
    session_id: str,
    last_question: str = "",
    last_answer: str = "",
    last_sql: str | None = None,
) -> tuple[str | None, str | None]:
    """Invoke the graph once and return (answer, sql).

    Intentionally does NOT handle interrupt prompting here — that must happen
    outside the console.status() spinner so the prompt is visible to the user.
    Returns (None, None) if the graph paused for confirmation (caller handles it).
    """
    initial_state = _build_initial_state(text, session_id, last_question, last_answer, last_sql)
    result = graph.invoke(initial_state, config=config)
    return result.get("answer"), result.get("sql_generated"), _extract_interrupt_prompt(result)


def main() -> None:
    """Start the interactive CLI session."""
    # Configure basic logging — file handler if log_dir is accessible
    try:
        from app.config import settings
        log_dir = settings.log_dir
        db_path = settings.sqlite_db_path
        gemini_api_key = settings.gemini_api_key
    except Exception:
        log_dir = "logs"
        db_path = "data/retail_agent.db"
        gemini_api_key = os.environ.get("GEMINI_API_KEY", "")

    os.makedirs(log_dir, exist_ok=True)
    os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else ".", exist_ok=True)

    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
    )

    # Initialise dependencies
    engine = get_engine(db_path)
    init_db(engine)

    from sqlalchemy.orm import sessionmaker
    SessionLocal = sessionmaker(bind=engine)

    bq_client = RealBigQueryClient(
        project=settings.gcp_project_id,
        maximum_bytes_billed=settings.bq_maximum_bytes_billed,
    )
    gemini_client = GeminiClient(api_key=gemini_api_key, model=settings.gemini_model)

    # ChromaDB is optional — degrade gracefully if unavailable
    chroma_client = None
    try:
        import chromadb
        from app.config import settings as s
        os.makedirs(s.chroma_persist_dir, exist_ok=True)
        chroma_client = chromadb.PersistentClient(path=s.chroma_persist_dir)
    except Exception as exc:
        logger.warning("ChromaDB unavailable — RAG disabled: %s", exc)

    session_id = uuid.uuid4().hex

    with SessionLocal() as db_session:
        graph = build_graph(
            bq_client=bq_client,
            chroma_client=chroma_client,
            db_session=db_session,
            gemini_client=gemini_client,
            user_id=settings.user_id,
        )

        # Each turn uses the same thread_id so MemorySaver can checkpoint state
        config = {"configurable": {"thread_id": session_id}}

        console.print(WELCOME)

        last_question: str = ""
        last_answer: str = ""
        last_sql: str | None = None

        while True:
            try:
                raw = Prompt.ask("[bold cyan]You[/bold cyan]")
            except (EOFError, KeyboardInterrupt):
                console.print("\n[dim]Session ended.[/dim]")
                break

            text = raw.strip()
            if not text:
                continue

            if _is_exit_command(text):
                console.print("[dim]Goodbye.[/dim]")
                break

            if _is_help_command(text):
                console.print(HELP_TEXT)
                continue

            with console.status("[dim]Thinking…[/dim]", spinner="dots"):
                try:
                    answer, sql, interrupt_prompt = _run_once(
                        graph, config, text, session_id,
                        last_question=last_question,
                        last_answer=last_answer,
                        last_sql=last_sql,
                    )
                except Exception as exc:
                    logger.exception("Unhandled graph error")
                    answer = f"An unexpected error occurred: {exc}"
                    sql = None
                    interrupt_prompt = None

            # Handle deletion confirmation OUTSIDE the spinner so the prompt is visible
            if interrupt_prompt:
                # Show the answer (e.g. NL-delete search results) before the prompt
                if answer:
                    _display_answer(answer)
                console.print(f"\n[bold yellow]{interrupt_prompt}[/bold yellow]")
                try:
                    user_response = Prompt.ask("[bold cyan]Confirm[/bold cyan]")
                except (EOFError, KeyboardInterrupt):
                    user_response = ""
                with console.status("[dim]Processing…[/dim]", spinner="dots"):
                    try:
                        resume_result = graph.invoke(Command(resume=user_response), config=config)
                        answer = resume_result.get("answer")
                        sql = resume_result.get("sql_generated")
                    except Exception as exc:
                        logger.exception("Unhandled graph error on resume")
                        answer = f"An unexpected error occurred: {exc}"
                        sql = None

            if answer:
                _display_answer(answer)
                # Only update "last" state after a real question (not commands)
                if not _is_slash_command(text):
                    last_question = text
                    last_answer = answer or ""
                    last_sql = sql
            else:
                console.print("[dim](No response)[/dim]")


if __name__ == "__main__":
    main()
