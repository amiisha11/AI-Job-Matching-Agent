"""Import Greenhouse and Lever listings into the existing job catalogue.

Each board is its own transaction. A failed request does not change job
rows and does not undo a board that already committed. Jobs that disappear
from a later response stay active. Country is never inferred from location.
"""

import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from providers.greenhouse.client import GreenhouseError, fetch_jobs
from providers.greenhouse.normalize import GreenhouseJob
from providers.lever.client import LeverError, fetch_postings
from providers.lever.normalize import LeverJob
from services.job_import import (
    NormalizedListing,
    record_provider_failure,
    save_listing_batch,
    _clip,
)
from services.search_catalog import UNKNOWN_COUNTRY_LABEL, UNKNOWN_SOURCE_COUNTRY
from settings import BoardTarget, get_greenhouse_boards, get_lever_sites

GREENHOUSE = "greenhouse"
LEVER = "lever"
DEFAULT_BOARD_LIMIT = 200
EXTERNAL_ID_LIMIT = 80
_GREENHOUSE_FAILURE = "The Greenhouse request could not be completed."
_LEVER_FAILURE = "The Lever request could not be completed."
_WRITE_FAILURE = "The board import could not be completed."


class ImportInterrupted(Exception):
    """Ctrl+C stopped the run. `results` are the boards that had already finished."""

    def __init__(self, results: tuple["BoardResult", ...]):
        super().__init__("The import was interrupted.")
        self.results = results


class BoardImportError(Exception):
    """One board failed unexpectedly. `results` are the boards that had already finished."""

    def __init__(self, results: tuple["BoardResult", ...]):
        super().__init__("The board import could not be completed.")
        self.results = results


@dataclass(frozen=True)
class BoardResult:
    """Counts for one board. `wrote` is true only when job rows were committed."""

    provider: str
    token: str
    status: str
    fetched: int
    inserted: int
    updated: int
    skipped: int
    failed: int
    wrote: bool
    error_message: str | None
    committed: bool = False


@dataclass(frozen=True)
class BoardsSummary:
    """The whole run. Empty configuration produces an empty result and no requests."""

    results: tuple[BoardResult, ...]
    wrote: bool

    @property
    def fetched(self) -> int:
        return sum(item.fetched for item in self.results)

    @property
    def inserted(self) -> int:
        return sum(item.inserted for item in self.results)

    @property
    def updated(self) -> int:
        return sum(item.updated for item in self.results)

    @property
    def skipped(self) -> int:
        return sum(item.skipped for item in self.results)

    @property
    def failed(self) -> int:
        return sum(item.failed for item in self.results)


def import_boards(
    *,
    commit: bool,
    session: Session | None = None,
    limit: int = DEFAULT_BOARD_LIMIT,
    greenhouse_boards: tuple[BoardTarget, ...] | None = None,
    lever_sites: tuple[BoardTarget, ...] | None = None,
    fetch_greenhouse=fetch_jobs,
    fetch_lever=fetch_postings,
    pause_seconds: float = 1.0,
    sleep=time.sleep,
    now=None,
) -> BoardsSummary:
    """Fetch the allowlisted boards. Nothing is written unless commit is true."""
    page_size = _limit(limit)
    if commit and session is None:
        raise RuntimeError("Commit mode needs a database session.")
    greenhouse = get_greenhouse_boards() if greenhouse_boards is None else greenhouse_boards
    lever = get_lever_sites() if lever_sites is None else lever_sites
    specs = [("greenhouse", item) for item in greenhouse] + [("lever", item) for item in lever]
    results: list[BoardResult] = []
    try:
        for index, (provider, board) in enumerate(specs):
            if index:
                sleep(pause_seconds)
            results.append(
                _import_one(
                    provider,
                    board,
                    commit=commit,
                    session=session,
                    limit=page_size,
                    fetch_greenhouse=fetch_greenhouse,
                    fetch_lever=fetch_lever,
                    now=now,
                )
            )
    except KeyboardInterrupt:
        if session is not None:
            session.rollback()
        raise ImportInterrupted(tuple(results)) from None
    except Exception as exc:
        raise BoardImportError(tuple(results)) from exc
    return BoardsSummary(results=tuple(results), wrote=any(item.wrote for item in results))


def _import_one(
    provider: str,
    board: BoardTarget,
    *,
    commit: bool,
    session: Session | None,
    limit: int,
    fetch_greenhouse,
    fetch_lever,
    now,
) -> BoardResult:
    try:
        jobs = _fetch(provider, board, fetch_greenhouse, fetch_lever)
    except (GreenhouseError, LeverError) as exc:
        message = str(exc) or _failure(provider)
        record_provider_failure(
            session,
            commit=commit,
            provider=provider,
            country=UNKNOWN_SOURCE_COUNTRY,
            query=board.token,
            message=message,
            now=now,
        )
        return _failed(provider, board.token, message)
    except Exception:
        message = _failure(provider)
        record_provider_failure(
            session,
            commit=commit,
            provider=provider,
            country=UNKNOWN_SOURCE_COUNTRY,
            query=board.token,
            message=message,
            now=now,
        )
        return _failed(provider, board.token, message)

    ready, skipped = _listings(provider, board, jobs, limit)
    batch = save_listing_batch(
        ready,
        session=session,
        commit=commit,
        provider=provider,
        country=UNKNOWN_SOURCE_COUNTRY,
        query=board.token,
        fetched=len(jobs),
        skipped=skipped,
        now=now,
        failure_message=_WRITE_FAILURE,
        reset_unverified=True,
    )
    if batch.error_message:
        return _failed(provider, board.token, batch.error_message, fetched=len(jobs))
    return BoardResult(
        provider=provider,
        token=board.token,
        status="success",
        fetched=len(jobs),
        inserted=batch.inserted,
        updated=batch.updated,
        skipped=skipped,
        failed=0,
        wrote=batch.wrote,
        error_message=None,
        committed=commit,
    )


def _fetch(provider: str, board: BoardTarget, fetch_greenhouse, fetch_lever):
    if provider == GREENHOUSE:
        return fetch_greenhouse(board.token, content=True)
    company = board.display_name or board.token
    return fetch_lever(board.token, company)


def _listings(provider: str, board: BoardTarget, jobs, limit: int) -> tuple[list[NormalizedListing], int]:
    ready: list[NormalizedListing] = []
    seen: set[str] = set()
    skipped = 0
    for job in jobs or []:
        item = _one(provider, board, job)
        if item is None or item.external_job_id in seen:
            skipped += 1
            continue
        seen.add(item.external_job_id)
        ready.append(item)
    if len(ready) > limit:
        skipped += len(ready) - limit
        ready = ready[:limit]
    return ready, skipped


def _one(provider: str, board: BoardTarget, job) -> NormalizedListing | None:
    if provider == GREENHOUSE and isinstance(job, GreenhouseJob):
        return _greenhouse(board, job)
    if provider == LEVER and isinstance(job, LeverJob):
        return _lever(board, job)
    return None


def _greenhouse(board: BoardTarget, job: GreenhouseJob) -> NormalizedListing | None:
    external_job_id = _external_id(board.token, job.external_job_id)
    company = _clip(board.display_name or job.company, 500)
    title = _clip(job.title, 500)
    location = _clip(job.location, 500)
    if not external_job_id or not company or not title or not location or not job.source_url:
        return None
    return NormalizedListing(
        source=GREENHOUSE,
        external_job_id=external_job_id,
        source_country=UNKNOWN_SOURCE_COUNTRY,
        title=title,
        company=company,
        location=location,
        description=job.description,
        source_url=job.source_url,
        posted_at=job.updated_at,
        description_is_snippet=False,
    )


def _lever(board: BoardTarget, job: LeverJob) -> NormalizedListing | None:
    external_job_id = _external_id(board.token, job.external_job_id)
    company = _clip(board.display_name or job.company, 500)
    title = _clip(job.title, 500)
    location = _clip(job.location, 500)
    source_url = job.apply_url or job.source_url
    if not external_job_id or not company or not title or not location or not source_url:
        return None
    return NormalizedListing(
        source=LEVER,
        external_job_id=external_job_id,
        source_country=UNKNOWN_SOURCE_COUNTRY,
        title=title,
        company=company,
        location=location,
        description=job.description,
        source_url=source_url,
        posted_at=job.created_at,
        description_is_snippet=False,
    )


def _external_id(token: str, provider_id: str) -> str | None:
    """Join the board key and provider id. Identifiers that cannot fit are skipped."""
    identifier = str(provider_id or "").strip()
    if not token or not identifier:
        return None
    external_job_id = f"{token}:{identifier}"
    if len(external_job_id) > EXTERNAL_ID_LIMIT:
        return None
    return external_job_id


def _failed(provider: str, token: str, message: str, *, fetched: int = 0) -> BoardResult:
    return BoardResult(
        provider=provider,
        token=token,
        status="error",
        fetched=fetched,
        inserted=0,
        updated=0,
        skipped=0,
        failed=1,
        wrote=False,
        error_message=message,
        committed=False,
    )


def _failure(provider: str) -> str:
    if provider == LEVER:
        return _LEVER_FAILURE
    return _GREENHOUSE_FAILURE


def _limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= DEFAULT_BOARD_LIMIT:
        raise RuntimeError(f"The import limit must be a whole number from 1 to {DEFAULT_BOARD_LIMIT}.")
    return limit
