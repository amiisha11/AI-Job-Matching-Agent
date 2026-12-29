"""Read public Lever postings for one site. The response body is never logged."""

import logging
import re

import requests

from providers.lever.normalize import LeverJob, normalize_postings

LOGGER = logging.getLogger("lever")
CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 15
POSTINGS_URL = "https://api.lever.co/v0/postings/{site}"
_SITE = re.compile(r"[A-Za-z0-9_-]+")


class LeverError(Exception):
    """A postings failure whose message contains no response body."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


def fetch_postings(
    site: str,
    company: str,
    *,
    session: requests.Session | None = None,
) -> list[LeverJob]:
    """Fetch JSON postings for one public Lever site.

    The postings payload does not include the employer name, so the caller
    supplies the company already known for that site.
    """
    site_name = _site(site)
    employer = " ".join(str(company or "").split())
    if not employer:
        raise LeverError("Lever company name is required.", 422)
    payload = _get_json(POSTINGS_URL.format(site=site_name), session)
    if not isinstance(payload, list):
        LOGGER.warning("Lever postings failed: invalid-shape")
        raise LeverError("Lever returned a response that could not be read.")
    return normalize_postings(payload, employer)


def _site(value: str) -> str:
    token = str(value or "").strip()
    if not token or _SITE.fullmatch(token) is None:
        raise LeverError("Lever site is not valid.", 422)
    return token


def _get_json(url: str, session: requests.Session | None):
    try:
        response = _get(url, session)
    except LeverError:
        raise
    except requests.Timeout:
        LOGGER.warning("Lever postings failed: timeout")
        raise LeverError("Lever did not respond in time.") from None
    except requests.RequestException:
        LOGGER.warning("Lever postings failed: network")
        raise LeverError("Lever could not be reached.") from None
    return _read(response)


def _get(url: str, session: requests.Session | None):
    client = session or requests
    return client.get(
        url,
        params={"mode": "json"},
        timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS),
    )


def _read(response):
    status = response.status_code
    if status == 404:
        LOGGER.warning("Lever postings failed: not-found")
        raise LeverError("The Lever site was not found.", 404)
    if status == 429:
        LOGGER.warning("Lever postings failed: quota")
        raise LeverError("Lever has reached its request limit. Try again later.", 429)
    if status >= 400:
        LOGGER.warning("Lever postings failed: http")
        raise LeverError("Lever is temporarily unavailable.", status)
    try:
        return response.json()
    except ValueError:
        LOGGER.warning("Lever postings failed: invalid-json")
        raise LeverError("Lever returned a response that could not be read.") from None
