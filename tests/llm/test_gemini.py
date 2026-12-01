import time
from unittest.mock import MagicMock, patch, call

import pytest

from app.llm.gemini import GeminiClient, GeminiUnavailableError


def make_client(**kwargs) -> GeminiClient:
    defaults = dict(
        api_key="test-key",
        model="gemini-3.8-flash",
        base_sleep=1.0,
        max_sleep=60.0,
        jitter_pct=0.0,  # disable jitter for deterministic tests
    )
    defaults.update(kwargs)
    return GeminiClient(**defaults)


class FakeRateLimitError(Exception):
    """Simulates google.api_core.exceptions.ResourceExhausted."""
    pass


def make_rate_limit_exc():
    exc = FakeRateLimitError("429 Resource exhausted")
    exc.__class__.__name__ = "ResourceExhausted"
    return exc


def test_success_on_first_attempt():
    client = make_client()
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = MagicMock(content="Total revenue: $1M")
    client._llm = mock_llm

    with patch("time.sleep") as mock_sleep:
        result = client.invoke_llm("What is revenue?")

    assert result == "Total revenue: $1M"
    mock_sleep.assert_not_called()


def test_single_retry_then_success():
    client = make_client(jitter_pct=0.0)
    mock_llm = MagicMock()

    class ResourceExhausted(Exception):
        pass

    rate_exc = ResourceExhausted("ResourceExhausted 429")
    success_response = MagicMock(content="answer")
    mock_llm.invoke.side_effect = [rate_exc, success_response]
    client._llm = mock_llm

    with patch("time.sleep") as mock_sleep:
        result = client.invoke_llm("q")

    assert result == "answer"
    mock_sleep.assert_called_once()


def test_sleep_duration_attempt_0_no_jitter():
    """With jitter_pct=0 and base=1.0, attempt 0 sleeps exactly 1.0s."""
    client = make_client(base_sleep=1.0, jitter_pct=0.0)
    duration = client._sleep_duration(0)
    assert duration == pytest.approx(1.0)


def test_sleep_duration_attempt_1_no_jitter():
    """With jitter_pct=0 and base=1.0, attempt 1 sleeps exactly 2.0s."""
    client = make_client(base_sleep=1.0, jitter_pct=0.0)
    duration = client._sleep_duration(1)
    assert duration == pytest.approx(2.0)


def test_sleep_duration_with_jitter_in_range():
    """With base=1.0, jitter_pct=0.20, attempt 0 sleep in [0.8, 1.2]."""
    client = make_client(base_sleep=1.0, jitter_pct=0.20)
    for _ in range(20):
        d = client._sleep_duration(0)
        assert 0.8 <= d <= 1.2, f"Duration {d} outside expected range"


def test_max_sleep_exceeded_raises():
    """When cumulative sleep would exceed max_sleep, GeminiUnavailableError is raised."""
    client = make_client(base_sleep=1.0, max_sleep=1.5, jitter_pct=0.0)
    mock_llm = MagicMock()

    class RateLimitError(Exception):
        pass
    RateLimitError.__name__ = "ResourceExhausted"

    mock_llm.invoke.side_effect = RateLimitError("rate limit")
    client._llm = mock_llm

    with patch("time.sleep"):
        with pytest.raises(GeminiUnavailableError):
            client.invoke_llm("q")


def test_non_rate_limit_error_raised_immediately():
    """Non-retryable errors (e.g. 400 bad request) are re-raised without any sleep."""
    client = make_client()
    mock_llm = MagicMock()
    mock_llm.invoke.side_effect = ValueError("model error")
    client._llm = mock_llm

    with patch("time.sleep") as mock_sleep:
        with pytest.raises(ValueError):
            client.invoke_llm("q")

    mock_sleep.assert_not_called()


def test_server_error_retried():
    """5xx server errors should be retried with backoff, same as 429."""
    client = make_client(base_sleep=1.0, max_sleep=5.0, jitter_pct=0.0)
    mock_llm = MagicMock()

    server_error = Exception("500 Internal Server Error")
    success = MagicMock(content="ok")
    mock_llm.invoke.side_effect = [server_error, success]
    client._llm = mock_llm

    with patch("time.sleep") as mock_sleep:
        result = client.invoke_llm("q")

    assert result == "ok"
    mock_sleep.assert_called_once()


def test_503_retried():
    """503 Service Unavailable should be retried."""
    client = make_client(base_sleep=1.0, max_sleep=5.0, jitter_pct=0.0)
    mock_llm = MagicMock()

    server_error = Exception("503 Service Unavailable")
    success = MagicMock(content="ok")
    mock_llm.invoke.side_effect = [server_error, success]
    client._llm = mock_llm

    with patch("time.sleep"):
        result = client.invoke_llm("q")

    assert result == "ok"


def test_on_wait_callback_called_with_duration():
    """on_wait callback is called with sleep duration before each sleep."""
    client = make_client(base_sleep=1.0, max_sleep=5.0, jitter_pct=0.0)
    mock_llm = MagicMock()

    class RateLimitError(Exception):
        pass
    RateLimitError.__name__ = "ResourceExhausted"

    success = MagicMock(content="done")
    mock_llm.invoke.side_effect = [RateLimitError("rl"), success]
    client._llm = mock_llm

    wait_durations = []
    with patch("time.sleep"):
        result = client.invoke_llm("q", on_wait=lambda d: wait_durations.append(d))

    assert result == "done"
    assert len(wait_durations) == 1
    assert wait_durations[0] == pytest.approx(1.0)
