"""Shared pytest setup for backend tests. The normal run never reaches Gemini."""

import pytest

from live_gemini import (
    LIVE_GEMINI_ENV,
    LIVE_GEMINI_MARKER,
    LIVE_GEMINI_SKIP_REASON,
    live_gemini_enabled,
)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        f"{LIVE_GEMINI_MARKER}: calls the real Gemini API. Runs only when {LIVE_GEMINI_ENV}=1.",
    )


def pytest_collection_modifyitems(config, items):
    """Skip live Gemini tests unless the run explicitly opted in."""
    if live_gemini_enabled():
        return
    skip = pytest.mark.skip(reason=LIVE_GEMINI_SKIP_REASON)
    for item in items:
        if item.get_closest_marker(LIVE_GEMINI_MARKER) is not None:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _block_real_gemini_client(request, monkeypatch):
    """Fail any test that builds a real Gemini client, unless it is an opted-in live test.

    pytest.fail raises a BaseException, so service code that catches
    Exception and falls back cannot hide the attempt.
    """
    if request.node.get_closest_marker(LIVE_GEMINI_MARKER) is not None and live_gemini_enabled():
        return
    from google import genai

    def blocked_client(*_args, **_kwargs):
        pytest.fail(
            "This test tried to create a real Gemini client. Pass a fake client, or mark a "
            f"live test with @pytest.mark.{LIVE_GEMINI_MARKER} and set {LIVE_GEMINI_ENV}=1.",
            pytrace=False,
        )

    monkeypatch.setattr(genai, "Client", blocked_client)
