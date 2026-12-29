"""Greenhouse and Lever listings in Discover. No live API and no database."""

import sys
from pathlib import Path

FRONTEND_DIR = Path(__file__).resolve().parent
if str(FRONTEND_DIR) not in sys.path:
    sys.path.insert(0, str(FRONTEND_DIR))

from display import (
    adzuna_attribution,
    country_label,
    greenhouse_attribution,
    job_is_unmatchable,
    jooble_attribution,
    lever_attribution,
    listing_notes_html,
    original_listing_link,
)
from test_discover import JOBS, MATCHES, _discover
from test_home_profile_saved import _markdown


def _greenhouse(**overrides):
    job = {
        "id": 90,
        "title": "Software Engineer",
        "company": "Acme Board",
        "location": "London, United Kingdom",
        "description": "Build services for the whole platform team.",
        "required_skills": [],
        "min_experience": 0,
        "source": "greenhouse",
        "source_country": "xx",
        "source_url": "https://boards.greenhouse.io/acme/jobs/42",
        "posted_at": "2026-11-22T10:30:00+00:00",
        "is_matchable": False,
        "requirements_available": False,
        "matchability_status": "unmatchable",
        "description_is_snippet": False,
    }
    job.update(overrides)
    return job


def _lever(**overrides):
    job = {
        "id": 91,
        "title": "Product Designer",
        "company": "North Labs",
        "location": "Berlin, Germany",
        "description": "Shape the product from the first sketch to release.",
        "required_skills": [],
        "min_experience": 0,
        "source": "lever",
        "source_country": "xx",
        "source_url": "https://jobs.lever.co/north/post-9/apply",
        "posted_at": "2026-11-22T10:30:00+00:00",
        "is_matchable": True,
        "requirements_available": True,
        "description_is_snippet": False,
    }
    job.update(overrides)
    return job


def test_provider_badges_keep_the_company_and_the_original_url():
    greenhouse = _greenhouse()
    lever = _lever()
    adzuna = {"source": "adzuna", "source_country": "in", "source_url": "https://www.adzuna.in/details/90"}
    jooble = {"source": "jooble", "source_country": "gb", "source_url": "https://uk.jooble.org/jdp/8"}

    greenhouse_badge = greenhouse_attribution(greenhouse)
    lever_badge = lever_attribution(lever)
    assert ">Greenhouse</a>" in greenhouse_badge
    assert "https://www.greenhouse.com/" in greenhouse_badge
    assert "Acme Board" not in greenhouse_badge
    assert ">Lever</a>" in lever_badge
    assert "https://www.lever.co/" in lever_badge
    assert "North Labs" not in lever_badge
    assert greenhouse_attribution(adzuna) == ""
    assert lever_attribution(jooble) == ""
    assert "https://boards.greenhouse.io/acme/jobs/42" in original_listing_link(greenhouse)
    assert "https://jobs.lever.co/north/post-9/apply" in original_listing_link(lever)
    assert ">Adzuna</a>" in adzuna_attribution(adzuna)
    assert "https://www.adzuna.in/" in adzuna_attribution(adzuna)
    assert ">Jooble</a>" in jooble_attribution(jooble)
    assert "https://uk.jooble.org/" in jooble_attribution(jooble)


def test_unknown_country_is_labeled_and_known_countries_stay_named():
    assert country_label("xx") == "Country not supplied"
    assert country_label("XX") == "Country not supplied"
    assert "XX" not in country_label("xx")
    assert country_label("gb") == "United Kingdom"
    assert country_label("in") == "India"
    assert country_label("") == ""
    notes = listing_notes_html(_greenhouse())
    assert "Country: Country not supplied" in notes
    assert "Source: Greenhouse" in notes
    assert "Salary not provided" not in notes
    assert "Work arrangement not specified" not in notes
    assert "Employment type not specified" not in notes
    assert "Minimum experience: 0" not in notes
    assert "United Kingdom" not in notes


def test_empty_board_skills_are_not_scored_and_manual_jobs_still_are():
    assert job_is_unmatchable(_lever()) is True
    assert job_is_unmatchable(_greenhouse()) is True
    manual = {"id": 7, "title": "Data Analyst", "required_skills": ["SQL"], "min_experience": 2}
    assert job_is_unmatchable(manual) is False
    adzuna = {
        "source": "adzuna",
        "source_country": "in",
        "required_skills": [],
        "is_matchable": False,
        "requirements_available": False,
    }
    assert job_is_unmatchable(adzuna) is True


def test_discover_shows_board_listings_without_a_manufactured_score():
    greenhouse = _greenhouse()
    lever = _lever()
    adzuna = {
        "id": 92,
        "title": "Adzuna Analyst",
        "company": "Northwind",
        "location": "Manchester",
        "description": "A short provider snippet.",
        "required_skills": [],
        "min_experience": 0,
        "source": "adzuna",
        "source_country": "gb",
        "source_url": "https://www.adzuna.co.uk/jobs/view/92",
        "is_matchable": False,
        "requirements_available": False,
        "description_is_snippet": True,
    }
    misleading = [
        *MATCHES,
        {"job": greenhouse, "total_score": 99, "skill_score": 70, "role_score": 20, "location_score": 9},
        {"job": lever, "total_score": 88, "skill_score": 70, "role_score": 10, "location_score": 8},
    ]
    with _discover(jobs=[*JOBS, greenhouse, lever, adzuna], saved=[], matches=misleading) as (app, calls):
        text = _markdown(app)
        assert ">Greenhouse</a>" in text
        assert "https://www.greenhouse.com/" in text
        assert "Acme Board" in text
        assert "London, United Kingdom · Country not supplied" in text
        assert "London, United Kingdom · United Kingdom" not in text
        assert "XX" not in text
        assert "https://boards.greenhouse.io/acme/jobs/42" in text
        assert ">Lever</a>" in text
        assert "https://www.lever.co/" in text
        assert "North Labs" in text
        assert "Berlin, Germany · Country not supplied" in text
        assert "https://jobs.lever.co/north/post-9/apply" in text
        assert text.count("Match score unavailable — insufficient verified skill information.") >= 2
        assert "Match 99" not in text
        assert "Match 88" not in text
        assert "Match 82" in text
        assert ">Adzuna</a>" in text
        assert "https://www.adzuna.co.uk/" in text
        assert "Manchester · United Kingdom" in text
        greenhouse_card = text.split("London, United Kingdom · Country not supplied", 1)[1].split("Match score unavailable", 1)[0]
        lever_card = text.split("Berlin, Germany · Country not supplied", 1)[1].split("Match score unavailable", 1)[0]
        for card in (greenhouse_card, lever_card):
            assert "Salary" not in card
            assert "Minimum experience" not in card
            assert "Employment type" not in card
            assert "Work arrangement" not in card
        assert any(button.key == "save-90" and button.label == "Save Job" for button in app.button)
        assert any(button.key == "save-91" and button.label == "Save Job" for button in app.button)

        next(button for button in app.button if button.key == "save-90").click().run()
        assert ("POST", "http://127.0.0.1:8001/jobs/90/save", {"candidate_id": 4}) in calls

        next(button for button in app.button if button.key == "detail-90").click().run()
        detail = _markdown(app)
        panel = detail.split("Job details", 1)[1].split("My Preparation Plan", 1)[0]
        assert "Build services for the whole platform team." in panel
        assert "provider supplied a description snippet" not in panel
        assert "Country: Country not supplied" in panel
        assert "Source: Greenhouse" in panel
        assert "<p class='detail-line prep-source'>Source: Greenhouse</p>" in detail
        assert "Salary not provided" not in panel
        assert "Work arrangement not specified" not in panel
        assert "Employment type not specified" not in panel
        assert "Minimum experience: 0" not in panel

    with _discover(jobs=[*JOBS, greenhouse, lever, adzuna], saved=[], matches=MATCHES) as (app, _calls):
        next(box for box in app.selectbox if box.label == "Country").set_value("gb").run()
        filtered = _markdown(app)
        assert "Software Engineer" not in filtered
        assert "Product Designer" not in filtered
        assert "Adzuna Analyst" in filtered
