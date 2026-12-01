import copy
import json
import re
from abc import ABC, abstractmethod
from pathlib import Path


class BQExecutionError(Exception):
    """Raised when BigQuery query execution fails."""


class BigQueryClient(ABC):
    """Abstract BigQuery client. Swap MockBigQueryClient for RealBigQueryClient in production."""

    @abstractmethod
    def run_query(self, sql: str) -> list[dict]:
        """Execute a validated SELECT query and return rows as list of dicts.

        Args:
            sql: A pre-validated SELECT SQL string.

        Returns:
            List of row dicts. Empty list if no rows returned.

        Raises:
            BQExecutionError: If query execution fails.
        """


class MockBigQueryClient(BigQueryClient):
    """Returns deterministic fixture data for development and testing.

    Keyword-matches the SQL against fixture keys to return appropriate data.
    Returns a fresh copy of fixture data on each call.
    """

    def __init__(self, fixtures_path: str | Path | None = None) -> None:
        if fixtures_path is None:
            fixtures_path = Path(__file__).parent.parent.parent / "fixtures" / "bq_fixtures.json"
        with open(fixtures_path) as f:
            self._fixtures: dict[str, list[dict]] = json.load(f)

    def run_query(self, sql: str) -> list[dict]:
        """Match SQL to a fixture by keyword and return a deep copy of the data."""
        sql_upper = sql.upper()
        # Priority matching: check fixture keys in order
        for key, rows in self._fixtures.items():
            if key.upper() in sql_upper:
                return copy.deepcopy(rows)
        # Default: return generic orders fixture
        return copy.deepcopy(self._fixtures.get("ORDERS", []))


class RealBigQueryClient(BigQueryClient):
    """Real BigQuery client using google-cloud-bigquery."""

    def __init__(
        self,
        project: str = "bigquery-public-data",
        maximum_bytes_billed: int = 1_000_000_000,
    ) -> None:
        from google.cloud import bigquery
        self.client = bigquery.Client(project=project)
        self._maximum_bytes_billed = maximum_bytes_billed

    def run_query(self, sql: str) -> list[dict]:
        try:
            from google.cloud import bigquery
            job_config = bigquery.QueryJobConfig(
                maximum_bytes_billed=self._maximum_bytes_billed
            )
            query_job = self.client.query(sql, job_config=job_config)
            rows = query_job.result()
            return [dict(row) for row in rows]
        except Exception as exc:
            raise BQExecutionError(f"BigQuery execution failed: {exc}") from exc
