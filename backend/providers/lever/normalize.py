"""Turn Lever postings into listings. Missing facts stay missing."""

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone

_BLOCK = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class LeverJob:
    """One public posting. Skills, salary, and workplace are not inferred."""

    external_job_id: str
    title: str
    company: str
    location: str
    source_url: str
    apply_url: str | None
    description: str
    created_at: datetime

    def as_dict(self) -> dict:
        """Fields a later import can store. Plain description text is complete."""
        return {
            "source": "lever",
            "external_job_id": self.external_job_id,
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "description": self.description,
            "description_status": "complete",
            "description_is_snippet": False,
            "source_url": self.source_url,
            "apply_url": self.apply_url,
            "posted_at": self.created_at.isoformat(),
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
            "matchability_reason": "Lever did not supply verified skill requirements.",
            "requirements_available": False,
        }


def normalize_postings(rows, company: str) -> list[LeverJob]:
    """Keep complete postings. The first copy of an external id is kept."""
    employer = _plain(company)
    if not employer:
        return []
    jobs: list[LeverJob] = []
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


def _one(row: dict, company: str) -> LeverJob | None:
    external_job_id = _plain(row.get("id"))
    title = _plain(row.get("text"))
    location = _location(row.get("categories"))
    source_url = _link(row.get("hostedUrl"))
    apply_url = _link(row.get("applyUrl")) or None
    description = _description(row)
    created_at = _created(row.get("createdAt"))
    if not all((external_job_id, title, location, source_url, description, created_at)):
        return None
    return LeverJob(
        external_job_id=external_job_id,
        title=title,
        company=company,
        location=location,
        source_url=source_url,
        apply_url=apply_url,
        description=description,
        created_at=created_at,
    )


def _description(row: dict) -> str:
    plain = _plain(row.get("descriptionPlain"))
    if plain:
        return plain
    return _strip_html(row.get("description"))


def _location(value) -> str:
    if isinstance(value, dict):
        return _plain(value.get("location"))
    return ""


def _strip_html(value) -> str:
    text = html.unescape(str(value or ""))
    text = _BLOCK.sub(" ", text)
    return " ".join(_TAG.sub(" ", text).split())


def _link(value) -> str:
    text = str(value or "").strip()
    if text.lower().startswith(("http://", "https://")):
        return text
    return ""


def _plain(value) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _created(value) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    millis = float(value)
    if millis < 0:
        return None
    try:
        return datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
