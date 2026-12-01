import pytest
from app.bq.client import BigQueryClient, MockBigQueryClient, RealBigQueryClient, BQExecutionError


def test_mock_client_returns_list_of_dicts(tmp_path):
    client = MockBigQueryClient()
    result = client.run_query("SELECT order_id FROM orders LIMIT 10")
    assert isinstance(result, list)
    assert len(result) > 0
    assert isinstance(result[0], dict)


def test_mock_client_orders_query():
    client = MockBigQueryClient()
    result = client.run_query("SELECT * FROM orders LIMIT 5")
    assert any("order_id" in row for row in result)


def test_mock_client_products_query():
    client = MockBigQueryClient()
    result = client.run_query("SELECT id, name FROM products LIMIT 5")
    assert any("id" in row for row in result)
    # Products fixture should be distinct from orders
    orders = client.run_query("SELECT * FROM orders LIMIT 5")
    assert result != orders


def test_mock_client_users_has_pii_columns():
    """Users fixture must have PII columns so masker integration is meaningful."""
    client = MockBigQueryClient()
    result = client.run_query("SELECT * FROM users LIMIT 5")
    assert len(result) > 0
    assert "email" in result[0]
    assert "first_name" in result[0]
    assert "last_name" in result[0]


def test_mock_client_returns_fresh_copy():
    """Each call returns a new list, not the same object."""
    client = MockBigQueryClient()
    result1 = client.run_query("SELECT * FROM orders LIMIT 5")
    result2 = client.run_query("SELECT * FROM orders LIMIT 5")
    assert result1 is not result2
    # Mutating result1 should not affect result2
    result1[0]["__test__"] = True
    assert "__test__" not in result2[0]


def test_real_client_wraps_errors_as_bq_execution_error(monkeypatch):
    """RealBigQueryClient wraps any execution exception as BQExecutionError."""
    from unittest.mock import MagicMock
    import google.cloud.bigquery as bq

    mock_client = MagicMock()
    mock_client.query.side_effect = Exception("simulated failure")

    client = RealBigQueryClient.__new__(RealBigQueryClient)
    client.client = mock_client

    with pytest.raises(BQExecutionError):
        client.run_query("SELECT 1")


def test_abc_enforcement():
    """Cannot instantiate BigQueryClient subclass without run_query."""
    class Incomplete(BigQueryClient):
        pass
    with pytest.raises(TypeError):
        Incomplete()


def test_mock_client_order_items_query():
    client = MockBigQueryClient()
    result = client.run_query("SELECT order_id, sale_price FROM order_items LIMIT 10")
    assert isinstance(result, list)
    assert len(result) > 0
