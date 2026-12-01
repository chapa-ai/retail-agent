import operator
import time
from typing import Annotated, Optional
from typing_extensions import TypedDict


class AgentState(TypedDict):
    # Conversation history (append-only)
    messages: Annotated[list, operator.add]

    # Lifecycle
    session_id: str           # UUID4, assigned at CLI session start
    start_time: float         # time.monotonic() snapshot at cycle entry

    # User input
    question: str             # Raw user input (natural language question)
    command: Optional[str]    # e.g. "/save MyReport", "/delete 3"; None for questions

    # RAG
    rag_hit: bool
    rag_result: Optional[dict]  # {"sql": str, "report_summary": str, "similarity": float} | None

    # SQL pipeline
    sql_generated: Optional[str]
    sql_attempts: int           # 0–2; counts generate_sql node calls this cycle

    # BigQuery results
    bq_result: Optional[list[dict]]     # Raw rows (may contain PII) — never sent to LLM
    masked_result: Optional[list[dict]] # PII-masked rows — safe for LLM

    # LLM output
    answer: Optional[str]

    # ChromaDB write metadata
    tables_used: Optional[str]  # comma-separated table names from SQL

    # Report deletion flow
    pending_delete_id: Optional[int]        # single-ID delete (/delete 5)
    pending_delete_ids: Optional[list[int]] # multi-ID delete (NL search result)
    confirmed: bool             # True only when user typed exact "YES" at interrupt

    # SQL retry error context
    bq_error: Optional[str]  # Last BQ or validation error message, used in retry prompts

    # Outcome
    status: str  # "success" | "failed" | "out_of_scope" | "cancelled"
