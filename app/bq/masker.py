from typing import Final

PII_COLUMNS: Final[frozenset[str]] = frozenset({
    "email", "first_name", "last_name", "full_name",
    "street_address", "phone", "date_of_birth",
    "latitude", "longitude",
})

REDACTED = "[REDACTED]"


class AllPIIError(ValueError):
    """Raised when every column in the result set is a PII column."""


def _mask_value(value):
    """Recursively mask PII in nested dicts and lists.

    This is the defence-in-depth backstop: even if a novel SQL bypass returns
    PII inside a nested struct (e.g. ARRAY_AGG returning rows as dicts),
    the PII is redacted before it reaches Gemini.
    """
    if isinstance(value, dict):
        return {
            k: REDACTED if k.lower() in PII_COLUMNS else _mask_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_mask_value(item) for item in value]
    return value


def mask_pii(rows: list[dict]) -> list[dict]:
    """Remove PII column values from BigQuery result rows.

    - Matches column names case-insensitively against PII_COLUMNS.
    - Replaces matched values with REDACTED sentinel.
    - Recursively masks PII in nested dicts and lists (defence-in-depth).
    - Never mutates the input list or its dicts.
    - Raises AllPIIError if every top-level column in every row is a PII column.
    - Returns empty list unchanged for empty input.
    """
    if not rows:
        return []

    # Check if all columns across all rows are PII
    all_keys = {k.lower() for row in rows for k in row}
    if all_keys and all_keys.issubset(PII_COLUMNS):
        raise AllPIIError(
            f"All columns are PII columns: {sorted(all_keys)}"
        )

    masked = []
    for row in rows:
        new_row = {}
        for key, value in row.items():
            if key.lower() in PII_COLUMNS:
                new_row[key] = REDACTED
            else:
                new_row[key] = _mask_value(value)
        masked.append(new_row)

    return masked
