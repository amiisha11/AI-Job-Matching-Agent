"""Turn Greenhouse job-board rows into listings. Missing facts stay missing."""

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone

_BLOCK = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class GreenhouseJob:
    """One public board listing. Skills, salary, and workplace are not inferred."""

    external_job_id: str
    title: str
    company: str
    location: str
    source_url: str
    description: str
    updated_at: datetime

    def as_dict(self) -> dict:
        """Fields a later import can store. A full description is not a snippet."""
        return {
            "source": "greenhouse",
            "external_job_id": self.external_job_id,
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "description": self.description,
            "description_status": "complete",
            "description_is_snippet": False,
            "source_url": self.source_url,
            "apply_url": self.source_url,
            "posted_at": self.updated_at.isoformat(),
            "source_country": None,
            "required_skills": [],
            "min_experience": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": None,
            "contract_type": None,
            "contract_time": None,
            "workplace": None,
            "is_matchable": False,
            "matchability_status": "unmatchable",
            "matchability_reason": "Greenhouse did not supply verified skill requirements.",
            "requirements_available": False,
        }


def normalize_jobs(rows, company: str) -> list[GreenhouseJob]:
    """Keep complete listings. The first copy of an external id is kept."""
    employer = _plain(company)
    if not employer:
        return []
    jobs: list[GreenhouseJob] = []
    seen: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        job = _one(row, employer)
        if job is None or job.external_job_id in seen:
            continue
        seen.add(job.external_job_id)
        jobs.append(job)
    return jobs


def strip_html(value) -> str:
    """Return visible text. Tags and script blocks are removed."""
    text = html.unescape(str(value or ""))
    text = _BLOCK.sub(" ", text)
    return " ".join(_TAG.sub(" ", text).split())


def _one(row: dict, company: str) -> GreenhouseJob | None:
    external_job_id = _identifier(row.get("id"))
    title = _plain(row.get("title"))
    location = _location(row.get("location"))
    source_url = _link(row.get("absolute_url"))
    description = strip_html(row.get("content"))
    updated_at = _updated(row.get("updated_at"))
    if not all((external_job_id, title, location, source_url, description, updated_at)):
        return None
    return GreenhouseJob(
        external_job_id=external_job_id,
        title=title,
        company=company,
        location=location,
        source_url=source_url,
        description=description,
        updated_at=updated_at,
    )


def _location(value) -> str:
    if isinstance(value, dict):
        return _plain(value.get("name"))
    return _plain(value)


def _identifier(value) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return _plain(value)


def _link(value) -> str:
    text = str(value or "").strip()
    if text.lower().startswith(("http://", "https://")):
        return text
    return ""


def _plain(value) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _updated(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
