"""Greenhouse public job board. No live HTTP calls."""

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.greenhouse.client import GreenhouseError, fetch_jobs
from providers.greenhouse.normalize import normalize_jobs

SECRET = "board-secret-body"
BOARD = "https://boards-api.greenhouse.io/v1/boards/acme"
JOBS = f"{BOARD}/jobs"


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = SECRET

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _job(**overrides):
    row = {
        "id": 42,
        "title": "Software Engineer",
        "location": {"name": "London"},
        "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
        "content": "<p>Build <b>services</b></p><script>alert(1)</script>",
        "updated_at": "2026-11-22T10:30:00Z",
    }
    row.update(overrides)
    return row


def _get(monkeypatch, routes):
    calls = []

    def get(url, params=None, timeout=None):
        calls.append({"url": url, "params": params, "timeout": timeout})
        result = routes.get(url)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("providers.greenhouse.client.requests.get", get)
    return calls


def _routes(jobs, board=None, jobs_error=None, board_error=None):
    return {
        BOARD: board_error or board or FakeResponse(200, {"name": "Acme"}),
        JOBS: jobs_error or FakeResponse(200, {"jobs": jobs}),
    }


def test_content_is_requested_and_listings_are_normalized(monkeypatch):
    calls = _get(monkeypatch, _routes([_job()]))

    jobs = fetch_jobs("acme", content=True)

    assert calls[0]["url"] == BOARD
    assert calls[1]["url"] == JOBS
    assert calls[1]["params"] == {"content": "true"}
    assert calls[1]["timeout"] == (5, 15)
    job = jobs[0].as_dict()
    assert job["source"] == "greenhouse"
    assert job["external_job_id"] == "42"
    assert job["title"] == "Software Engineer"
    assert job["company"] == "Acme"
    assert job["location"] == "London"
    assert job["source_url"] == "https://boards.greenhouse.io/acme/jobs/42"
    assert job["apply_url"] == job["source_url"]
    assert job["description"] == "Build services"
    assert "script" not in job["description"]
    assert job["description_is_snippet"] is False
    assert job["description_status"] == "complete"
    assert job["posted_at"] == "2026-11-22T10:30:00+00:00"
    assert job["required_skills"] == []
    assert job["min_experience"] is None
    assert job["salary_min"] is None
    assert job["workplace"] is None
    assert job["requirements_available"] is False
    assert job["is_matchable"] is False


def test_content_false_is_sent_as_requested(monkeypatch):
    calls = _get(monkeypatch, _routes([_job(content="")]))
    assert fetch_jobs("acme", content=False) == []
    assert calls[1]["params"] == {"content": "false"}


def test_missing_essential_fields_are_skipped():
    rows = [
        _job(id=None),
        _job(title="  "),
        _job(location={}),
        _job(absolute_url="not-a-url"),
        _job(content="<p></p>"),
        _job(updated_at="yesterday"),
        "not-a-job",
        _job(id=7, title="Designer", content="Draw &amp; ship"),
    ]
    kept = normalize_jobs(rows, "Acme")
    assert [job.external_job_id for job in kept] == ["7"]
    assert kept[0].description == "Draw & ship"
    assert normalize_jobs([_job()], "") == []


def test_duplicate_ids_keep_the_first_listing():
    rows = [_job(title="First"), _job(title="Second")]
    kept = normalize_jobs(rows, "Acme")
    assert [job.title for job in kept] == ["First"]


def test_offset_timestamp_is_converted_to_utc():
    job = normalize_jobs([_job(updated_at="2026-11-22T05:30:00-05:00")], "Acme")[0]
    assert job.updated_at == datetime(2026, 11, 22, 10, 30, tzinfo=timezone.utc)


def test_http_timeout_and_malformed_json_are_safe(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    cases = [
        ({JOBS: FakeResponse(500, {"error": SECRET})}, "temporarily unavailable"),
        ({JOBS: FakeResponse(404, {"error": SECRET})}, "not found"),
        ({JOBS: FakeResponse(429, {"error": SECRET})}, "request limit"),
        ({BOARD: FakeResponse(404, {"error": SECRET})}, "not found"),
        ({JOBS: requests.Timeout(SECRET)}, "did not respond"),
        ({JOBS: requests.ConnectionError(SECRET)}, "could not be reached"),
        ({JOBS: FakeResponse(200, ValueError(SECRET))}, "could not be read"),
        ({JOBS: FakeResponse(200, ["not", "an", "object"])}, "could not be read"),
        ({JOBS: FakeResponse(200, {"jobs": "nope"})}, "could not be read"),
        ({BOARD: FakeResponse(200, {"name": ""})}, "company name"),
    ]
    for routes, phrase in cases:
        payload = {
            BOARD: FakeResponse(200, {"name": "Acme"}),
            JOBS: FakeResponse(200, {"jobs": [_job()]}),
        }
        payload.update(routes)
        _get(monkeypatch, payload)
        with pytest.raises(GreenhouseError) as caught:
            fetch_jobs("acme")
        assert phrase in str(caught.value)
        assert SECRET not in str(caught.value)
    assert SECRET not in caplog.text


def test_an_invalid_board_token_does_not_call_greenhouse(monkeypatch):
    calls = _get(monkeypatch, _routes([_job()]))
    with pytest.raises(GreenhouseError) as caught:
        fetch_jobs("acme/../other")
    assert caught.value.status_code == 422
    assert calls == []
