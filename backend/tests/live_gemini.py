"""Opt-in switch for tests that call the real Gemini API.

The normal test run never calls Gemini. Set RUN_LIVE_GEMINI_TESTS=1 in the
shell to run tests marked live_gemini. They use GEMINI_API_KEY.
"""

import os

LIVE_GEMINI_ENV = "RUN_LIVE_GEMINI_TESTS"
LIVE_GEMINI_MARKER = "live_gemini"
LIVE_GEMINI_SKIP_REASON = (
    f"Live Gemini test skipped. Set {LIVE_GEMINI_ENV}=1 to run it. "
    "It uses GEMINI_API_KEY and makes a real API call."
)
_ENABLED_VALUES = {"1", "true", "yes"}


def live_gemini_enabled(environ=None) -> bool:
    """Return true only when the opt-in variable is explicitly switched on."""
    source = os.environ if environ is None else environ
    return str(source.get(LIVE_GEMINI_ENV, "")).strip().casefold() in _ENABLED_VALUES
