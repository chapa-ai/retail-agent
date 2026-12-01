import re
import unicodedata
from typing import Final

import sqlglot
from sqlglot import exp as sqlexp

from app.bq.masker import PII_COLUMNS

# Tables that contain PII columns — only these need the whole-row struct leak check.
# Other tables (orders, order_items, products) have no PII, so selecting their
# alias as a value (e.g. COUNT(*) AS orders) is harmless.
PII_TABLES: Final[frozenset[str]] = frozenset({"users"})

FORBIDDEN_TOKENS: Final[frozenset[str]] = frozenset({
    "INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER",
    "TRUNCATE", "MERGE", "EXECUTE", "EXEC", "CALL", "GRANT", "REVOKE",
})

ALLOWED_DATASET: Final[str] = "thelook_ecommerce"

# Sqlglot Func class names that can serialize rows, bypassing column-level PII masking.
# e.g. SELECT TO_JSON_STRING(u) → sqlglot normalises to JSONFormat.
# Note: CONCAT is intentionally NOT banned — it's commonly used for display formatting
# (e.g. CONCAT(brand, ' ', category)) and PII columns are already blocked by name.
BANNED_FUNC_CLASSES: Final[frozenset[str]] = frozenset({
    "JSONFORMAT",   # TO_JSON_STRING, TO_JSON
    "FORMAT",       # FORMAT()
})


class SQLValidationError(ValueError):
    """Raised when generated SQL fails safety validation."""


def _parse_sql(sql: str) -> sqlexp.Expression:
    """Parse SQL into a sqlglot AST. Raises SQLValidationError on parse failure."""
    try:
        return sqlglot.parse_one(sql, dialect="bigquery")
    except Exception as exc:
        raise SQLValidationError(f"SQL could not be parsed: {exc}") from exc


def _check_pii_columns(parsed: sqlexp.Expression) -> None:
    """Reject SQL that selects PII columns even when aliased.

    Uses sqlglot Column nodes so `SELECT email AS x` is caught.
    Also blocks selecting a table alias as a value (`SELECT u FROM users u`)
    which returns the entire row including PII fields.
    """
    # Collect CTE names so we can exclude them — selecting a CTE name as a column
    # is a normal scalar reference, not a whole-row struct leak.
    cte_names: set[str] = set()
    for cte in parsed.find_all(sqlexp.CTE):
        if cte.alias:
            cte_names.add(cte.alias.lower())

    # Collect aliases and bare names of PII tables only. Selecting a PII table's
    # alias as a value (SELECT u FROM users u) returns the entire row including
    # PII fields. Non-PII tables (orders, products, etc.) are harmless, so
    # COUNT(*) AS orders or similar column aliases don't trigger false positives.
    pii_table_aliases: set[str] = set()
    for table in parsed.find_all(sqlexp.Table):
        name = table.name.lower()
        if name in cte_names:
            continue  # CTE reference, not a physical table
        if name in PII_TABLES:
            pii_table_aliases.add(name)
            if table.alias:
                pii_table_aliases.add(table.alias.lower())

    for col in parsed.find_all(sqlexp.Column):
        col_name = col.name.lower()
        if col_name in PII_COLUMNS:
            raise SQLValidationError(
                f"Selection of PII column '{col_name}' is not permitted. "
                "Remove it from your SELECT list."
            )
        # Block selecting a PII table alias as a value (returns full row as struct)
        if col_name in pii_table_aliases and not col.table:
            raise SQLValidationError(
                f"Selecting table alias '{col.name}' as a value is not permitted — "
                "it returns the entire row including PII fields. Select specific columns instead."
            )


def _check_no_star(parsed: sqlexp.Expression) -> None:
    """Reject SELECT * and SELECT alias.* — forces explicit column listing.

    Allows COUNT(*) and similar aggregates — only SELECT-level stars are blocked.
    """
    for star in parsed.find_all(sqlexp.Star):
        # Walk up: if the star is inside a function call (COUNT, etc.), it's fine
        parent = star.parent
        while parent is not None:
            if isinstance(parent, (sqlexp.Func, sqlexp.Anonymous)):
                break  # star is inside a function — allowed
            if isinstance(parent, sqlexp.Select):
                raise SQLValidationError(
                    "SELECT * is not permitted. List columns explicitly to avoid PII leaks."
                )
            parent = parent.parent


def _check_banned_functions(parsed: sqlexp.Expression) -> None:
    """Reject row-serialization functions that bypass column-level PII masking.

    sqlglot normalises function names to class names (e.g. TO_JSON_STRING → JSONFormat).
    We match on these normalised class names.
    """
    for func in parsed.find_all(sqlexp.Func):
        cls_name = type(func).__name__.upper()
        if cls_name in BANNED_FUNC_CLASSES:
            # Get a readable name for the error message
            display_name = func.sql(dialect="bigquery").split("(")[0]
            raise SQLValidationError(
                f"Function '{display_name}' is not permitted — it can serialize "
                "entire rows, bypassing PII masking."
            )


def _check_dataset_allowlist(parsed: sqlexp.Expression) -> None:
    """Reject table references outside the allowed dataset.

    Uses sqlglot Table nodes so comma-joins and backtick variations are all caught.
    Bare table names (no dataset prefix) are allowed.
    """
    for table in parsed.find_all(sqlexp.Table):
        db = table.db  # dataset part of project.dataset.table
        if not db:
            continue  # bare table name — allowed
        if db.lower().strip('`') != ALLOWED_DATASET.lower():
            full_name = table.sql(dialect="bigquery")
            raise SQLValidationError(
                f"Table '{full_name}' is outside the allowed dataset "
                f"'{ALLOWED_DATASET}'. Only thelook_ecommerce tables are permitted."
            )


def validate_sql(sql: str) -> str:
    """Validate and normalize a SQL string.

    Steps:
    1. Strip markdown code fences (```sql ... ```)
    2. Normalize Unicode to NFKC and reject non-ASCII characters
    3. Strip -- single-line comments
    4. Strip /* */ block comments
    5. Strip trailing semicolons
    6. Assert non-empty
    7. Assert first token is SELECT (case-insensitive)
    8. Assert no semicolons (multi-statement injection)
    9. Assert no forbidden tokens (whole-word match)
    10–13. sqlglot AST checks: PII columns, SELECT *, banned functions, dataset allowlist
    14. Append LIMIT 1000 if no LIMIT clause present

    Returns the cleaned, safe SQL. Raises SQLValidationError on any violation.
    """
    # Step 1: strip markdown code fences that some LLMs emit
    cleaned = re.sub(r"^```(?:sql)?\s*", "", sql.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    # Step 2: Unicode normalization — NFKC collapses fullwidth/lookalike chars;
    #         reject anything left that isn't ASCII (defense-in-depth)
    cleaned = unicodedata.normalize("NFKC", cleaned)
    if not cleaned.isascii():
        raise SQLValidationError("SQL contains non-ASCII characters")

    # Step 3: strip single-line comments
    cleaned = re.sub(r"--[^\n]*", "", cleaned)
    # Step 4: strip block comments
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)
    # Step 5: strip trailing semicolons so LIMIT append is valid SQL
    cleaned = cleaned.rstrip("; \t\n")
    cleaned = cleaned.strip()

    # Step 6: empty check
    if not cleaned:
        raise SQLValidationError("Empty SQL after comment stripping")

    # Step 7: first token must be SELECT or WITH (CTEs are read-only)
    first_token = cleaned.split()[0].upper()
    if first_token not in ("SELECT", "WITH"):
        raise SQLValidationError(
            f"SQL must begin with SELECT, got: {first_token!r}"
        )

    # Step 8: no semicolons — blocks multi-statement injection
    if ";" in cleaned:
        raise SQLValidationError("Semicolons are not permitted in SQL")

    # Step 9: no forbidden tokens (whole-word)
    all_tokens = set(re.findall(r"\b[A-Z_]+\b", cleaned.upper()))
    forbidden_found = all_tokens & FORBIDDEN_TOKENS
    if forbidden_found:
        raise SQLValidationError(
            f"Forbidden SQL keyword(s): {sorted(forbidden_found)}"
        )

    # Steps 10–13: sqlglot AST checks (fail closed — parse failure = rejection)
    parsed = _parse_sql(cleaned)
    _check_pii_columns(parsed)
    _check_no_star(parsed)
    _check_banned_functions(parsed)
    _check_dataset_allowlist(parsed)

    # Step 14: enforce LIMIT
    if not re.search(r"\bLIMIT\b", cleaned, re.IGNORECASE):
        cleaned = cleaned + "\nLIMIT 1000"

    return cleaned
