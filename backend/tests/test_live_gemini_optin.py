"""The live Gemini test is opt-in, and the normal run cannot build a real client.

No test here calls Gemini. The end-to-end checks run pytest in a child
process with GEMINI_API_KEY blanked.
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import conftest
from live_gemini import LIVE_GEMINI_ENV, LIVE_GEMINI_SKIP_REASON, live_gemini_enabled
from services.ai_service import embed_skill_strings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LIVE_TEST = Path("backend") / "tests" / "test_live_embeddings.py"


@pytest.mark.parametrize("value", [None, "", "0", "false", "no", "off", "2", "  "])
def test_live_gemini_is_off_unless_explicitly_enabled(value):
    environ = {} if value is None else {LIVE_GEMINI_ENV: value}

    assert live_gemini_enabled(environ) is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", " yes ", "Yes"])
def test_live_gemini_switches_on_only_with_an_explicit_value(value):
    assert live_gemini_enabled({LIVE_GEMINI_ENV: value}) is True


class _Item:
    def __init__(self, marked: bool):
        self.marked = marked
        self.added = []

    def get_closest_marker(self, name):
        return SimpleNamespace(name=name) if self.marked and name == "live_gemini" else None

    def add_marker(self, marker):
        self.added.append(marker)


def test_collection_skips_only_marked_tests_by_default(monkeypatch):
    monkeypatch.delenv(LIVE_GEMINI_ENV, raising=False)
    live, normal = _Item(marked=True), _Item(marked=False)

    conftest.pytest_collection_modifyitems(None, [live, normal])

    assert [marker.name for marker in live.added] == ["skip"]
    assert live.added[0].kwargs["reason"] == LIVE_GEMINI_SKIP_REASON
    assert normal.added == []


def test_collection_keeps_marked_tests_when_opted_in(monkeypatch):
    monkeypatch.setenv(LIVE_GEMINI_ENV, "1")
    live = _Item(marked=True)

    conftest.pytest_collection_modifyitems(None, [live])

    assert live.added == []


def test_a_normal_test_cannot_build_a_real_gemini_client():
    from google import genai

    with pytest.raises(pytest.fail.Exception, match="real Gemini client"):
        genai.Client(api_key="test-key")


def test_service_fallback_cannot_hide_a_real_client_attempt():
    with (
        patch("services.ai_service.get_gemini_api_key", return_value="test-key"),
        pytest.raises(pytest.fail.Exception, match="real Gemini client"),
    ):
        embed_skill_strings(["Python"])


def _run_live_file(opt_in: bool) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop(LIVE_GEMINI_ENV, None)
    if opt_in:
        env[LIVE_GEMINI_ENV] = "1"
    # A blank key already in the environment stops .env from supplying the real one.
    env["GEMINI_API_KEY"] = ""
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(LIVE_TEST), "-rs", "-vv", "-p", "no:cacheprovider"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_live_file_is_skipped_with_a_clear_reason_by_default():
    result = _run_live_file(opt_in=False)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 skipped" in result.stdout
    assert f"Set {LIVE_GEMINI_ENV}=1 to run it" in result.stdout


def test_live_file_runs_when_opted_in():
    # With the key blanked, an opted-in run reaches the test body and stops at
    # the missing-key check, before any network call.
    result = _run_live_file(opt_in=True)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed" in result.stdout
    assert "skipped" not in result.stdout
    assert "GEMINI_API_KEY is missing" in result.stdout
