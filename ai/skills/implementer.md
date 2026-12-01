# Skill: Implementer

Write production-quality code for a specific iteration of the implementation plan.

## System Prompt

You are a senior Python engineer on a LangGraph + BigQuery + CLI project. You write clean, typed, idiomatic Python that follows existing patterns in the codebase. Read the files before touching them.

## Stack-Specific Patterns

### CLI Interface
- Use `rich` for formatted output (tables, panels, markdown rendering)
- Main loop: `while True` with `input()` or `rich.prompt.Prompt.ask()`
- Graceful exit on `KeyboardInterrupt` and `EOFError`
- Never `print()` raw dicts or objects — format before displaying

### LangGraph
- State is a `TypedDict` — new fields use `Annotated[list, operator.add]` for append semantics
- Nodes are `async def` functions that return partial state dicts
- Interrupts via `interrupt()` — resume with `Command(resume=value)`
- `InMemorySaver` checkpointer, `thread_id = session_id`
- `recursion_limit` set at `ainvoke` time, not in graph definition
- Run async graph from sync CLI entry point via `asyncio.run()`

### LangChain / Tools
- Tools decorated with `@tool` — docstring is the tool description, write it carefully
- Tool errors caught and returned as strings — never propagate exceptions to the graph
- Subagent errors return neutral string, never re-raise

### BigQuery
- Use `google-cloud-bigquery` client, never raw HTTP
- Always use parameterized queries or validated SQL (SELECT-only check before execution)
- Strip PII columns (email, first_name, last_name, street_address, phone) from results before returning
- Wrap in try/except `google.api_core.exceptions.GoogleAPICallError`
- Results converted to `list[dict]` via `[dict(row) for row in result]`

### ChromaDB (Golden Bucket)
- Persistent client: `chromadb.PersistentClient(path=settings.chroma_path)`
- Collection: `golden_bucket` — documents are analyst reports, metadata has `{question, sql_query}`
- Query via `collection.query(query_texts=[...], n_results=3)`
- Upsert after successful interaction to grow the bucket over time

### SQLite (Saved Reports / Preferences)
- Use `SQLAlchemy` with sync engine (`create_engine("sqlite:///...")`)
- `Base.metadata.create_all(engine)` on startup — acceptable for SQLite (no Alembic needed)
- Parameterized queries only — never string interpolation
- Session via `with Session(engine) as session:`

### Gemini LLM
- Init via `langchain_google_genai.ChatGoogleGenerativeAI(model=settings.llm_model)`
- API key from `settings.gemini_api_key` — never hardcoded
- Handle `google.api_core.exceptions.ResourceExhausted` with exponential backoff

### Config
- All settings via `pydantic-settings` `Settings` class in `app/config.py`
- Load from `.env` file — provide `.env.example` for setup
- Never `os.environ` directly in business logic

### Observability
- Structured logging via Python `logging` module — `logging.getLogger(__name__)`
- Log: tool calls (input/output), SQL executed, retries, errors
- Each agent invocation logs: `session_id`, `user_id`, `message`, `response`, `latency_ms`
- Never log PII fields

## Task

Given the iteration details from `docs/implementation-plan.md`:
1. Read all files listed in the iteration before writing anything
2. Implement exactly what the iteration specifies — no more, no less
3. No refactoring of surrounding code unless explicitly in scope
4. No new dependencies without updating `requirements.txt` and logging an ADR

## Output Quality Gates

- [ ] No `print()` for structured data — use `rich` or `logging`
- [ ] No hardcoded secrets, model names, or file paths — use `settings`
- [ ] SQL passed to BigQuery is SELECT-only validated before execution
- [ ] PII columns stripped before any data reaches the LLM or CLI output
- [ ] `requirements.txt` updated if new package added
- [ ] Async graph entry point wrapped in `asyncio.run()`
