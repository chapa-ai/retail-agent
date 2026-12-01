import pytest
from app.bq.masker import mask_pii, AllPIIError, PII_COLUMNS, REDACTED


def test_pii_columns_count():
    """9 PII columns: personal identifiers only. name/gender/age removed to allow
    product name and demographic queries. See ADR-008 for the rationale."""
    assert len(PII_COLUMNS) == 9


def test_email_is_masked():
    rows = [{"email": "user@example.com", "order_id": 42}]
    result = mask_pii(rows)
    assert result[0]["email"] == REDACTED
    assert result[0]["order_id"] == 42


@pytest.mark.parametrize("col_name", sorted(PII_COLUMNS))
def test_each_pii_column_masked(col_name):
    rows = [{col_name: "sensitive_value", "order_id": 1}]
    result = mask_pii(rows)
    assert result[0][col_name] == REDACTED
    assert result[0]["order_id"] == 1


@pytest.mark.parametrize("col_name", ["EMAIL", "Email", "FIRST_NAME", "First_Name"])
def test_case_insensitive_masking(col_name):
    rows = [{col_name: "sensitive", "product_id": 99}]
    result = mask_pii(rows)
    assert result[0][col_name] == REDACTED
    assert result[0]["product_id"] == 99


def test_non_pii_passthrough():
    rows = [{"order_id": 1, "sale_price": 29.99, "status": "complete"}]
    result = mask_pii(rows)
    assert result == rows


def test_input_not_mutated():
    original = [{"email": "x@y.com", "order_id": 1}]
    original_copy = [dict(r) for r in original]
    mask_pii(original)
    assert original == original_copy


def test_returns_new_list():
    rows = [{"order_id": 1}]
    result = mask_pii(rows)
    assert result is not rows


def test_all_pii_raises():
    rows = [{"email": "a@b.com", "first_name": "Alice"}]
    with pytest.raises(AllPIIError):
        mask_pii(rows)


def test_empty_input_returns_empty():
    assert mask_pii([]) == []


def test_multiple_rows_all_masked():
    rows = [
        {"email": "a@b.com", "order_id": 1},
        {"email": "c@d.com", "order_id": 2},
    ]
    result = mask_pii(rows)
    assert result[0]["email"] == REDACTED
    assert result[1]["email"] == REDACTED
    assert result[0]["order_id"] == 1
    assert result[1]["order_id"] == 2


def test_mixed_pii_and_non_pii():
    rows = [{
        "email": "x@y.com",
        "first_name": "Alice",
        "order_id": 42,
        "sale_price": 19.99,
    }]
    result = mask_pii(rows)
    assert result[0]["email"] == REDACTED
    assert result[0]["first_name"] == REDACTED
    assert result[0]["order_id"] == 42
    assert result[0]["sale_price"] == 19.99


# ---------------------------------------------------------------------------
# Recursive masking (defence-in-depth for nested structs)
# ---------------------------------------------------------------------------

def test_nested_dict_pii_masked():
    """PII inside a nested dict (e.g. from a struct column) is redacted."""
    rows = [{"user_data": {"email": "x@y.com", "id": 1}, "order_id": 42}]
    result = mask_pii(rows)
    assert result[0]["user_data"]["email"] == REDACTED
    assert result[0]["user_data"]["id"] == 1
    assert result[0]["order_id"] == 42


def test_nested_list_of_dicts_pii_masked():
    """PII inside a list of dicts (e.g. from ARRAY_AGG) is redacted."""
    rows = [{
        "users": [
            {"email": "a@b.com", "id": 1},
            {"email": "c@d.com", "id": 2},
        ],
        "count": 2,
    }]
    result = mask_pii(rows)
    assert result[0]["users"][0]["email"] == REDACTED
    assert result[0]["users"][1]["email"] == REDACTED
    assert result[0]["users"][0]["id"] == 1
    assert result[0]["count"] == 2


def test_deeply_nested_pii_masked():
    """PII multiple levels deep is still redacted."""
    rows = [{"data": {"inner": {"first_name": "Alice", "value": 100}}}]
    result = mask_pii(rows)
    assert result[0]["data"]["inner"]["first_name"] == REDACTED
    assert result[0]["data"]["inner"]["value"] == 100


def test_nested_non_pii_passthrough():
    """Non-PII nested values pass through unchanged."""
    rows = [{"data": {"category": "Electronics", "price": 29.99}}]
    result = mask_pii(rows)
    assert result[0]["data"]["category"] == "Electronics"
    assert result[0]["data"]["price"] == 29.99


def test_nested_input_not_mutated():
    """Recursive masking must not mutate the input."""
    inner = {"email": "x@y.com", "id": 1}
    rows = [{"user": inner, "order_id": 42}]
    mask_pii(rows)
    assert inner["email"] == "x@y.com"
