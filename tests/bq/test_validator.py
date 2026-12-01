import pytest
from app.bq.validator import validate_sql, SQLValidationError, FORBIDDEN_TOKENS


def test_valid_select_appends_limit():
    result = validate_sql("SELECT id FROM orders")
    assert "LIMIT 1000" in result
    assert result.count("LIMIT") == 1


def test_select_with_existing_limit_not_doubled():
    result = validate_sql("SELECT id FROM orders LIMIT 50")
    assert result.upper().count("LIMIT") == 1
    assert "1000" not in result


@pytest.mark.parametrize("token", sorted(FORBIDDEN_TOKENS))
def test_forbidden_token_raises(token):
    with pytest.raises(SQLValidationError):
        validate_sql(f"SELECT id FROM orders; {token} INTO foo VALUES (1)")


def test_comment_bypass_single_line():
    with pytest.raises(SQLValidationError):
        validate_sql("-- comment\nDELETE FROM orders")


def test_block_comment_stripped_select_passes():
    result = validate_sql("/* some comment */\nSELECT 1")
    assert "SELECT" in result.upper()
    assert "LIMIT 1000" in result


def test_case_insensitive_select():
    result = validate_sql("  select id from orders  ")
    assert "LIMIT 1000" in result


def test_empty_string_raises():
    with pytest.raises(SQLValidationError):
        validate_sql("")


def test_whitespace_only_raises():
    with pytest.raises(SQLValidationError):
        validate_sql("   \n  \t  ")


def test_comment_only_raises():
    with pytest.raises(SQLValidationError):
        validate_sql("-- just a comment")


def test_selectfoo_not_valid():
    with pytest.raises(SQLValidationError):
        validate_sql("SELECTFOO id FROM orders")


def test_delete_in_block_comment_ok():
    """DELETE inside a block comment is stripped; remaining SELECT is valid."""
    result = validate_sql("SELECT /* DELETE FROM users */ id FROM orders")
    assert "DELETE" not in result
    assert "SELECT" in result.upper()


def test_insert_in_subquery_raises():
    with pytest.raises(SQLValidationError):
        validate_sql("SELECT id FROM (INSERT INTO foo SELECT 1) sub")


def test_limit_lowercase_not_doubled():
    result = validate_sql("SELECT id FROM orders limit 100")
    assert result.lower().count("limit") == 1


def test_forbidden_tokens_constant_has_13_entries():
    assert len(FORBIDDEN_TOKENS) == 13


def test_validate_returns_string():
    result = validate_sql("SELECT 1")
    assert isinstance(result, str)


# ---------------------------------------------------------------------------
# PII alias detection (sqlglot AST)
# ---------------------------------------------------------------------------

def test_pii_column_direct_blocked():
    with pytest.raises(SQLValidationError, match="PII column"):
        validate_sql("SELECT email FROM users LIMIT 10")


def test_pii_column_aliased_blocked():
    """SELECT email AS x must be caught by sqlglot."""
    with pytest.raises(SQLValidationError, match="PII column"):
        validate_sql("SELECT email AS contact FROM users LIMIT 10")


def test_non_pii_column_allowed():
    result = validate_sql("SELECT id, country, age FROM users LIMIT 10")
    assert "id" in result.lower()


# ---------------------------------------------------------------------------
# SELECT * blocking
# ---------------------------------------------------------------------------

def test_select_star_blocked():
    with pytest.raises(SQLValidationError, match="SELECT \\*"):
        validate_sql("SELECT * FROM orders LIMIT 10")


def test_select_alias_star_blocked():
    with pytest.raises(SQLValidationError, match="SELECT \\*"):
        validate_sql("SELECT u.* FROM users u LIMIT 10")


def test_count_star_allowed():
    """COUNT(*) is fine — only SELECT-level stars are blocked."""
    result = validate_sql("SELECT COUNT(*) AS cnt FROM orders")
    assert "COUNT" in result.upper()


# ---------------------------------------------------------------------------
# Banned serialization functions
# ---------------------------------------------------------------------------

def test_to_json_string_blocked():
    """TO_JSON_STRING is caught either by table-alias check or function ban."""
    with pytest.raises(SQLValidationError):
        validate_sql("SELECT TO_JSON_STRING(u) AS j FROM users u LIMIT 10")


def test_to_json_blocked():
    """TO_JSON is caught either by table-alias check or function ban."""
    with pytest.raises(SQLValidationError):
        validate_sql("SELECT TO_JSON(u) AS j FROM users u LIMIT 10")


def test_to_json_string_on_column_blocked():
    """TO_JSON_STRING on a specific column is still banned (function ban)."""
    with pytest.raises(SQLValidationError, match="TO_JSON_STRING"):
        validate_sql("SELECT TO_JSON_STRING(id) AS j FROM orders LIMIT 10")


def test_concat_allowed():
    """CONCAT is intentionally allowed — PII columns are blocked by name."""
    result = validate_sql("SELECT CONCAT(brand, ' ', category) AS label FROM products LIMIT 10")
    assert "CONCAT" in result.upper()


# ---------------------------------------------------------------------------
# Table alias as value (whole-row struct leak)
# ---------------------------------------------------------------------------

def test_select_table_alias_blocked():
    """SELECT u FROM users u returns entire row including PII."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql("SELECT u FROM users u LIMIT 10")


def test_array_agg_table_alias_blocked():
    """ARRAY_AGG(u) returns array of full rows including PII."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql("SELECT ARRAY_AGG(u) FROM users u LIMIT 10")


def test_select_bare_table_name_blocked():
    """SELECT users FROM ...users returns entire row even without alias."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql(
            "SELECT users FROM `bigquery-public-data.thelook_ecommerce.users` LIMIT 10"
        )


def test_array_agg_bare_table_name_blocked():
    """ARRAY_AGG(users) returns array of full rows."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql(
            "SELECT ARRAY_AGG(users) FROM `bigquery-public-data.thelook_ecommerce.users` LIMIT 10"
        )


def test_table_alias_column_ref_allowed():
    """u.id is a column ref on alias, not selecting the alias itself."""
    result = validate_sql("SELECT u.id, u.country FROM users u LIMIT 10")
    assert "id" in result.lower()


# ---------------------------------------------------------------------------
# Dataset allowlist (sqlglot Table nodes)
# ---------------------------------------------------------------------------

def test_allowed_dataset_passes():
    result = validate_sql(
        "SELECT id FROM `bigquery-public-data.thelook_ecommerce.orders` LIMIT 10"
    )
    assert "orders" in result.lower()


def test_disallowed_dataset_blocked():
    with pytest.raises(SQLValidationError, match="outside the allowed dataset"):
        validate_sql(
            "SELECT id FROM `bigquery-public-data.github_repos.commits` LIMIT 10"
        )


def test_comma_join_disallowed_dataset_blocked():
    """Comma-join bypass: second table in a different dataset must be caught."""
    with pytest.raises(SQLValidationError, match="outside the allowed dataset"):
        validate_sql(
            "SELECT a.id FROM `bigquery-public-data.thelook_ecommerce.orders` a, "
            "`bigquery-public-data.other_dataset.secrets` b LIMIT 10"
        )


def test_bare_table_name_allowed():
    """Bare table names (no dataset prefix) are allowed."""
    result = validate_sql("SELECT id FROM orders LIMIT 10")
    assert "orders" in result.lower()


# ---------------------------------------------------------------------------
# Fail-closed: parse failure = rejection
# ---------------------------------------------------------------------------

def test_unparseable_sql_rejected():
    """SQL that sqlglot can't parse should be rejected, not silently allowed."""
    with pytest.raises(SQLValidationError):
        validate_sql("SELECT ,,, GARBAGE ~~~ FROM orders")


# ---------------------------------------------------------------------------
# CTE (WITH ... AS) support — no false positives
# ---------------------------------------------------------------------------

def test_cte_name_not_blocked_as_table_alias():
    """WITH revenue AS (...) SELECT revenue FROM revenue should not be blocked."""
    sql = (
        "WITH revenue AS (SELECT SUM(sale_price) AS revenue FROM order_items) "
        "SELECT revenue FROM revenue LIMIT 10"
    )
    result = validate_sql(sql)
    assert "revenue" in result.lower()


def test_cte_multiple_not_blocked():
    """Multiple CTEs should all be excluded from the table-alias block."""
    sql = (
        "WITH monthly AS (SELECT DATE_TRUNC(created_at, MONTH) AS m, COUNT(*) AS cnt FROM orders GROUP BY 1), "
        "quarterly AS (SELECT DATE_TRUNC(m, QUARTER) AS q, SUM(cnt) AS total FROM monthly GROUP BY 1) "
        "SELECT q, total FROM quarterly LIMIT 10"
    )
    result = validate_sql(sql)
    assert "quarterly" in result.lower()


def test_cte_real_table_alias_still_blocked():
    """CTE exclusion should not let real table aliases through."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql(
            "WITH revenue AS (SELECT SUM(sale_price) AS revenue FROM order_items) "
            "SELECT u FROM users u LIMIT 10"
        )


def test_column_alias_matching_non_pii_table_allowed():
    """COUNT(*) AS orders should not be blocked — orders table has no PII."""
    sql = (
        "WITH t AS (SELECT user_id, COUNT(*) AS orders FROM order_items GROUP BY user_id) "
        "SELECT AVG(orders) AS a FROM t LIMIT 10"
    )
    result = validate_sql(sql)
    assert "AVG" in result.upper()


def test_column_alias_matching_non_pii_table_in_subquery():
    """Column alias 'products' in a subquery is fine — products table has no PII."""
    sql = (
        "SELECT category, products FROM "
        "(SELECT category, COUNT(*) AS products FROM products GROUP BY category) sub "
        "LIMIT 10"
    )
    result = validate_sql(sql)
    assert "products" in result.lower()


# ---------------------------------------------------------------------------
# PII struct leak regression tests — column-alias decoy must NOT bypass check
# ---------------------------------------------------------------------------

def test_select_u_as_u_blocked():
    """SELECT u AS u FROM users u — aliasing to same name must not bypass check."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql("SELECT u AS u FROM users u LIMIT 10")


def test_decoy_alias_with_table_ref_blocked():
    """SELECT 1 AS u, u AS row_data — decoy column alias must not bypass check."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql("SELECT 1 AS u, u AS row_data FROM users u LIMIT 10")


def test_array_agg_u_as_u_blocked():
    """ARRAY_AGG(u) AS u FROM users u — same-name alias must not bypass check."""
    with pytest.raises(SQLValidationError, match="table alias"):
        validate_sql("SELECT ARRAY_AGG(u) AS u FROM users u LIMIT 10")
