"""Unit tests for the shared model retry policy."""
import model_retry


def test_retryable_markers():
    assert model_retry.is_retryable("HTTP 429: too many requests")
    assert model_retry.is_retryable("connection reset by peer")
    assert model_retry.is_retryable("upstream overloaded, temporarily unavailable")
    assert model_retry.is_retryable("failed to parse tool call arguments")
    assert not model_retry.is_retryable("401 unauthorized")


def test_parse_retry_after_variants():
    assert model_retry.parse_retry_after("7") == 7.0
    assert model_retry.parse_retry_after("Retry-After: 3") == 3.0
    assert model_retry.parse_retry_after('{"retry_after": 12}') == 12.0
    assert model_retry.parse_retry_after("") is None
    assert model_retry.parse_retry_after("no number here") is None


def test_backoff_is_bounded_and_uses_retry_after():
    assert model_retry.backoff_delay(0, retry_after=2.0) == 2.0
    # A hostile Retry-After cannot stall a turn past the cap.
    assert model_retry.backoff_delay(0, retry_after=10_000) == model_retry.MAX_DELAY
    for attempt in range(20):
        d = model_retry.backoff_delay(attempt)
        assert 0 < d <= model_retry.MAX_DELAY * 1.5


def test_backoff_grows_then_caps():
    early = [model_retry.backoff_delay(i) for i in range(3)]
    late = [model_retry.backoff_delay(i) for i in range(10, 13)]
    assert max(late) > max(early)
    assert all(d <= model_retry.MAX_DELAY * 1.5 for d in late)
