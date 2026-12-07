"""Lever public postings. No live HTTP calls."""

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.lever.client import LeverError, fetch_postings
from providers.lever.normalize import normalize_postings

SECRET = "lever-secret-body"
URL = "https://api.lever.co/v0/postings/acme"


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = SECRET

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _posting(**overrides):
    row = {
        "id": "post-9",
        "text": "Product Designer",
        "categories": {"location": "Berlin", "team": "Design"},
        "hostedUrl": "https://jobs.lever.co/acme/post-9",
        "applyUrl": "https://jobs.lever.co/acme/post-9/apply",
        "descriptionPlain": "Shape the product.",
        "description": "<p>HTML fallback</p>",
        "createdAt": 1763800200000,
    }
    row.update(overrides)
    return row


def _get(monkeypatch, result):
    calls = []

    def get(url, params=None, timeout=None):
        calls.append({"url": url, "params": params, "timeout": timeout})
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("providers.lever.client.requests.get", get)
    return calls


def test_postings_keep_plain_text_and_original_urls(monkeypatch):
    calls = _get(monkeypatch, FakeResponse(200, [_posting()]))

    job = fetch_postings("acme", "Acme Studio")[0].as_dict()

    assert calls[0]["url"] == URL
    assert calls[0]["params"] == {"mode": "json"}
    assert calls[0]["timeout"] == (5, 15)
    assert job["source"] == "lever"
    assert job["external_job_id"] == "post-9"
    assert job["title"] == "Product Designer"
    assert job["company"] == "Acme Studio"
    assert job["location"] == "Berlin"
    assert job["source_url"] == "https://jobs.lever.co/acme/post-9"
    assert job["apply_url"] == "https://jobs.lever.co/acme/post-9/apply"
    assert job["description"] == "Shape the product."
    assert job["description_is_snippet"] is False
    assert job["description_status"] == "complete"
    assert job["posted_at"] == datetime.fromtimestamp(1763800200000 / 1000, tz=timezone.utc).isoformat()
    assert job["required_skills"] == []
    assert job["min_experience"] is None
    assert job["salary_min"] is None
    assert job["workplace"] is None
    assert job["contract_time"] is None
    assert job["requirements_available"] is False
    assert job["is_matchable"] is False


def test_html_is_used_only_when_plain_text_is_missing():
    job = normalize_postings(
        [_posting(descriptionPlain="", description="<div>Lead <b>design</b></div><style>x{}</style>")],
        "Acme Studio",
    )[0]
    assert job.description == "Lead design"


def test_optional_fields_and_invalid_rows_are_skipped():
    rows = [
        _posting(id=""),
        _posting(text=None),
        _posting(categories=None),
        _posting(categories={"team": "Design"}),
        _posting(hostedUrl=""),
        _posting(createdAt=None),
        _posting(createdAt=-1),
        "not-a-posting",
        _posting(id="kept", applyUrl=None, descriptionPlain="Ready"),
    ]
    kept = normalize_postings(rows, "Acme Studio")
    assert [job.external_job_id for job in kept] == ["kept"]
    assert kept[0].apply_url is None
    assert kept[0].source_url.startswith("https://")
    assert normalize_postings([_posting()], "   ") == []


def test_duplicate_ids_keep_the_first_posting():
    kept = normalize_postings([_posting(text="First"), _posting(text="Second")], "Acme")
    assert [job.title for job in kept] == ["First"]


def test_http_timeout_and_malformed_json_are_safe(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    cases = [
        (FakeResponse(500, {"error": SECRET}), "temporarily unavailable"),
        (FakeResponse(404, {"error": SECRET}), "not found"),
        (FakeResponse(429, {"error": SECRET}), "request limit"),
        (requests.Timeout(SECRET), "did not respond"),
        (requests.ConnectionError(SECRET), "could not be reached"),
        (FakeResponse(200, ValueError(SECRET)), "could not be read"),
        (FakeResponse(200, {"data": SECRET}), "could not be read"),
    ]
    for result, phrase in cases:
        _get(monkeypatch, result)
        with pytest.raises(LeverError) as caught:
            fetch_postings("acme", "Acme Studio")
        assert phrase in str(caught.value)
        assert SECRET not in str(caught.value)
    assert SECRET not in caplog.text


def test_a_missing_company_or_site_does_not_call_lever(monkeypatch):
    calls = _get(monkeypatch, FakeResponse(200, [_posting()]))
    with pytest.raises(LeverError) as missing:
        fetch_postings("acme", " ")
    assert missing.value.status_code == 422
    with pytest.raises(LeverError):
        fetch_postings("acme/jobs", "Acme")
    assert calls == []
