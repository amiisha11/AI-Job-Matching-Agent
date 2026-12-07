"""Read one public Greenhouse job board. The response body is never logged."""

import logging
import re

import requests

from providers.greenhouse.normalize import GreenhouseJob, normalize_jobs

LOGGER = logging.getLogger("greenhouse")
CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 15
BOARD_URL = "https://boards-api.greenhouse.io/v1/boards/{token}"
JOBS_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")


class GreenhouseError(Exception):
    """A board failure whose message contains no response body."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


def fetch_jobs(
    board_token: str,
    *,
    content: bool = True,
    session: requests.Session | None = None,
) -> list[GreenhouseJob]:
    """Fetch one public board. `content` asks Greenhouse for the full description."""
    token = _board_token(board_token)
    board = _get_json(BOARD_URL.format(token=token), None, session, "board")
    company = _company(board)
    payload = _get_json(
        JOBS_URL.format(token=token),
        {"content": "true" if content else "false"},
        session,
        "jobs",
    )
    rows = payload.get("jobs")
    if not isinstance(rows, list):
        LOGGER.warning("Greenhouse jobs failed: invalid-shape")
        raise GreenhouseError("Greenhouse returned a response that could not be read.")
    return normalize_jobs(rows, company)


def _board_token(value: str) -> str:
    token = str(value or "").strip()
    if not token or _TOKEN.fullmatch(token) is None:
        raise GreenhouseError("Greenhouse board token is not valid.", 422)
    return token


def _company(board: dict) -> str:
    name = " ".join(str(board.get("name") or "").split()) if isinstance(board, dict) else ""
    if not name:
        LOGGER.warning("Greenhouse board failed: missing-company")
        raise GreenhouseError("Greenhouse did not include a company name.")
    return name


def _get_json(url: str, params: dict | None, session: requests.Session | None, label: str) -> dict:
    try:
        response = _get(url, params, session)
    except GreenhouseError:
        raise
    except requests.Timeout:
        LOGGER.warning("Greenhouse %s failed: timeout", label)
        raise GreenhouseError("Greenhouse did not respond in time.") from None
    except requests.RequestException:
        LOGGER.warning("Greenhouse %s failed: network", label)
        raise GreenhouseError("Greenhouse could not be reached.") from None
    return _read(response, label)


def _get(url: str, params: dict | None, session: requests.Session | None):
    client = session or requests
    return client.get(url, params=params, timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS))


def _read(response, label: str) -> dict:
    status = response.status_code
    if status == 404:
        LOGGER.warning("Greenhouse %s failed: not-found", label)
        raise GreenhouseError("The Greenhouse job board was not found.", 404)
    if status == 429:
        LOGGER.warning("Greenhouse %s failed: quota", label)
        raise GreenhouseError("Greenhouse has reached its request limit. Try again later.", 429)
    if status >= 400:
        LOGGER.warning("Greenhouse %s failed: http", label)
        raise GreenhouseError("Greenhouse is temporarily unavailable.", status)
    try:
        body = response.json()
    except ValueError:
        LOGGER.warning("Greenhouse %s failed: invalid-json", label)
        raise GreenhouseError("Greenhouse returned a response that could not be read.") from None
    if not isinstance(body, dict):
        LOGGER.warning("Greenhouse %s failed: invalid-json", label)
        raise GreenhouseError("Greenhouse returned a response that could not be read.")
    return body
