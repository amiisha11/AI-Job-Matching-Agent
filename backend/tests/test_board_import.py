"""Greenhouse and Lever catalogue import. SQLite only. No live HTTP."""

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from import_boards import main
from models import Base, Job, JobSyncLog
from providers.greenhouse.client import GreenhouseError
from providers.greenhouse.normalize import GreenhouseJob
from providers.lever.normalize import LeverJob
from services.adzuna import AdzunaJob, AdzunaSearch
from services.board_import import (
    UNKNOWN_COUNTRY_LABEL,
    UNKNOWN_SOURCE_COUNTRY,
    BoardImportError,
    ImportInterrupted,
    import_boards,
)
from services.job_import import import_adzuna_jobs
from settings import (
    BoardTarget,
    get_greenhouse_boards,
    get_lever_sites,
    greenhouse_board_warnings,
    lever_site_warnings,
)

WHEN = datetime(2026, 11, 22, 10, 30, tzinfo=timezone.utc)
SECRET = "board-response-secret"


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    yield db
    db.close()


def _greenhouse(**overrides) -> GreenhouseJob:
    values = {
        "external_job_id": "42",
        "title": "Software Engineer",
        "company": "Acme Board",
        "location": "London, United Kingdom",
        "source_url": "https://boards.greenhouse.io/acme/jobs/42",
        "description": "Build services for the platform.",
        "updated_at": WHEN,
    }
    values.update(overrides)
    return GreenhouseJob(**values)


def _lever(**overrides) -> LeverJob:
    values = {
        "external_job_id": "post-9",
        "title": "Product Designer",
        "company": "Site Token",
        "location": "Berlin, Germany",
        "source_url": "https://jobs.lever.co/acme/post-9",
        "apply_url": "https://jobs.lever.co/acme/post-9/apply",
        "description": "Shape the product from start to finish.",
        "created_at": WHEN,
    }
    values.update(overrides)
    return LeverJob(**values)


def _targets():
    return (
        (BoardTarget("acme", None), BoardTarget("beta", "Beta Labs")),
        (BoardTarget("acme", "Acme Studio"),),
    )


def _run(session, *, greenhouse, lever, commit=True, limit=200, boards=None, sites=None, pause=1.0):
    calls = []
    sleeps = []
    greenhouse_boards, lever_sites = boards if boards is not None else _targets()[0], sites if sites is not None else _targets()[1]

    def fetch_greenhouse(token, *, content=True, session=None):
        calls.append(("greenhouse", token, content))
        result = greenhouse[token]
        if isinstance(result, Exception):
            raise result
        return result

    def fetch_lever(token, company):
        calls.append(("lever", token, company))
        result = lever[token]
        if isinstance(result, Exception):
            raise result
        return result

    summary = import_boards(
        commit=commit,
        session=session,
        limit=limit,
        greenhouse_boards=greenhouse_boards,
        lever_sites=lever_sites,
        fetch_greenhouse=fetch_greenhouse,
        fetch_lever=fetch_lever,
        pause_seconds=pause,
        sleep=lambda seconds: sleeps.append(seconds),
        now=lambda: WHEN,
    )
    session.expire_all()
    return summary, calls, sleeps


def _manual() -> Job:
    return Job(
        title="Manual Role",
        company="BrightStack",
        location="Bengaluru",
        description="Sample listing",
        required_skills=["Python"],
        min_experience=2,
    )


def test_allowlist_parses_names_and_ignores_placeholders(monkeypatch):
    monkeypatch.setenv("GREENHOUSE_BOARDS", " your_greenhouse_boards_here ")
    monkeypatch.setenv("LEVER_SITES", "")
    assert get_greenhouse_boards() == ()
    assert get_lever_sites() == ()

    monkeypatch.setenv(
        "GREENHOUSE_BOARDS",
        " acme , beta=Beta Labs , acme=Ignored , bad token , =Missing , your_greenhouse_boards_here ",
    )
    monkeypatch.setenv("LEVER_SITES", "north=North Wind, south")
    assert [(item.token, item.display_name) for item in get_greenhouse_boards()] == [
        ("acme", None),
        ("beta", "Beta Labs"),
    ]
    assert [(item.token, item.display_name) for item in get_lever_sites()] == [
        ("north", "North Wind"),
        ("south", None),
    ]


def test_placeholder_configuration_fetches_nothing(monkeypatch):
    monkeypatch.setenv("GREENHOUSE_BOARDS", "your_greenhouse_boards_here")
    monkeypatch.setenv("LEVER_SITES", "your_lever_sites_here")

    def boom(*_args, **_kwargs):
        raise AssertionError("board requested")

    summary = import_boards(commit=False, fetch_greenhouse=boom, fetch_lever=boom, sleep=boom)
    assert summary.results == ()
    assert summary.fetched == 0
    assert summary.wrote is False
    assert UNKNOWN_SOURCE_COUNTRY == "xx"
    assert UNKNOWN_COUNTRY_LABEL == "Country not supplied"


def test_dry_run_writes_nothing(session):
    session.add(_manual())
    session.commit()
    summary, calls, sleeps = _run(
        session,
        greenhouse={"acme": [_greenhouse()], "beta": [_greenhouse(external_job_id="7", title="Analyst")]},
        lever={"acme": [_lever()]},
        commit=False,
    )

    assert summary.inserted == 3
    assert summary.wrote is False
    assert calls[0] == ("greenhouse", "acme", True)
    assert sleeps == [1.0, 1.0]
    assert session.scalar(select(func.count()).select_from(Job)) == 1
    assert session.scalar(select(func.count()).select_from(JobSyncLog)) == 0
    assert session.scalar(select(Job).where(Job.source.is_not(None))) is None


def test_successful_import_stores_full_descriptions_and_unknown_country(session):
    summary, calls, _sleeps = _run(
        session,
        greenhouse={
            "acme": [_greenhouse()],
            "beta": [_greenhouse(external_job_id="7", title="Analyst", company="Ignored")],
        },
        lever={"acme": [_lever()]},
    )

    rows = list(session.scalars(select(Job).order_by(Job.source, Job.external_job_id)))
    by_source = {(row.source, row.external_job_id): row for row in rows}
    greenhouse = by_source[("greenhouse", "acme:42")]
    named = by_source[("greenhouse", "beta:7")]
    lever = by_source[("lever", "acme:post-9")]
    assert summary.inserted == 3
    assert summary.updated == 0
    assert summary.wrote is True
    assert calls[1] == ("greenhouse", "beta", True)
    assert calls[2] == ("lever", "acme", "Acme Studio")
    assert greenhouse.company == "Acme Board"
    assert greenhouse.location == "London, United Kingdom"
    assert greenhouse.source_country == "xx"
    assert greenhouse.source_url == "https://boards.greenhouse.io/acme/jobs/42"
    assert greenhouse.description == "Build services for the platform."
    assert greenhouse.description_is_snippet is False
    assert named.company == "Beta Labs"
    assert named.source_country == "xx"
    assert lever.company == "Acme Studio"
    assert lever.location == "Berlin, Germany"
    assert lever.source_country == "xx"
    assert lever.source_url == "https://jobs.lever.co/acme/post-9/apply"
    assert lever.description_is_snippet is False
    assert all(row.category_label is None and row.category_tag is None for row in rows)


def test_repeated_import_updates_the_same_primary_key(session):
    _run(session, greenhouse={"acme": [_greenhouse()], "beta": []}, lever={"acme": []}, sites=())
    first_id = session.scalar(select(Job.id))
    summary, _calls, _sleeps = _run(
        session,
        greenhouse={"acme": [_greenhouse(title="Senior Software Engineer")], "beta": []},
        lever={},
        boards=(BoardTarget("acme", None),),
        sites=(),
    )

    rows = list(session.scalars(select(Job)))
    assert summary.inserted == 0
    assert summary.updated == 1
    assert len(rows) == 1
    assert rows[0].id == first_id
    assert rows[0].title == "Senior Software Engineer"


def test_providers_keep_separate_rows_and_adzuna_stays_a_snippet(session):
    manual = _manual()
    session.add(manual)
    session.commit()
    adzuna = AdzunaJob(
        title="Adzuna Role",
        company="Northwind",
        location="London",
        created="2026-11-21T09:00:00Z",
        redirect_url="https://www.adzuna.co.uk/jobs/land/ad/100",
        external_id="acme:42",
        description="Build Python services.",
    )

    def search(**_kwargs):
        return AdzunaSearch(status_code=200, jobs=[adzuna])

    import_adzuna_jobs(
        country="gb",
        what="Python Developer",
        limit=5,
        commit=True,
        session=session,
        search=search,
        now=lambda: WHEN,
    )
    session.expire_all()
    _run(
        session,
        greenhouse={"acme": [_greenhouse(title="Greenhouse Role")]},
        lever={"acme": [_lever(external_job_id="42", title="Lever Role")]},
        boards=(BoardTarget("acme", None),),
        sites=(BoardTarget("acme", "Acme Studio"),),
    )

    rows = list(session.scalars(select(Job).order_by(Job.id)))
    stored_manual = session.scalar(select(Job).where(Job.source.is_(None)))
    adzuna_row = session.scalar(select(Job).where(Job.source == "adzuna"))
    greenhouse_row = session.scalar(select(Job).where(Job.source == "greenhouse"))
    lever_row = session.scalar(select(Job).where(Job.source == "lever"))
    assert len(rows) == 4
    assert stored_manual.title == "Manual Role"
    assert stored_manual.required_skills == ["Python"]
    assert stored_manual.min_experience == 2
    assert stored_manual.is_matchable is True
    assert stored_manual.requirements_available is True
    assert adzuna_row.title == "Adzuna Role"
    assert adzuna_row.source_country == "gb"
    assert adzuna_row.description_is_snippet is True
    assert adzuna_row.external_job_id == "acme:42"
    assert greenhouse_row.title == "Greenhouse Role"
    assert greenhouse_row.source_country == "xx"
    assert greenhouse_row.description_is_snippet is False
    assert lever_row.title == "Lever Role"
    assert lever_row.external_job_id == "acme:42"


def test_missing_experience_is_stored_without_becoming_a_requirement(session):
    _run(
        session,
        greenhouse={"acme": [_greenhouse()]},
        lever={},
        boards=(BoardTarget("acme", None),),
        sites=(),
    )

    job = session.scalar(select(Job))
    assert job.min_experience == 0
    assert job.required_skills == []
    assert job.is_matchable is False
    assert job.requirements_available is False
    assert job.matchability_status == "unmatchable"
    assert "skill" in job.matchability_reason.casefold()
    assert "0 year" not in job.matchability_reason.casefold()


def test_lever_uses_the_hosted_url_when_apply_url_is_missing(session):
    _run(
        session,
        greenhouse={},
        lever={"acme": [_lever(apply_url=None), _lever(external_job_id="post-2")]},
        boards=(),
        sites=(BoardTarget("acme", "Acme Studio"),),
    )

    rows = {row.external_job_id: row for row in session.scalars(select(Job))}
    assert rows["acme:post-9"].source_url == "https://jobs.lever.co/acme/post-9"
    assert rows["acme:post-2"].source_url == "https://jobs.lever.co/acme/post-9/apply"
    assert session.scalar(select(func.count()).select_from(Job)) == 2


def test_external_ids_that_cannot_fit_are_skipped_without_truncation(session):
    kept = "y" * 77
    too_long = "z" * 78
    _run(
        session,
        greenhouse={"ab": [_greenhouse(external_job_id=kept), _greenhouse(external_job_id=too_long, title="Too Long")]},
        lever={},
        boards=(BoardTarget("ab", "Alpha Beta"),),
        sites=(),
    )

    stored = [row.external_job_id for row in session.scalars(select(Job))]
    assert stored == [f"ab:{kept}"]
    assert len(stored[0]) == 80
    assert f"ab:{too_long}" not in stored
    assert all(not item.startswith("ab:" + too_long[:10]) for item in stored)


def test_a_failed_board_does_not_change_rows_or_undo_another_board(session):
    session.add(_manual())
    session.commit()
    _run(
        session,
        greenhouse={"acme": [_greenhouse(title="Keep")]},
        lever={},
        boards=(BoardTarget("acme", None),),
        sites=(),
    )
    summary, _calls, _sleeps = _run(
        session,
        greenhouse={"acme": RuntimeError(f"body {SECRET}")},
        lever={"north": [_lever(title="Added After Failure")]},
        boards=(BoardTarget("acme", None),),
        sites=(BoardTarget("north", "North Wind"),),
    )

    kept = session.scalar(select(Job).where(Job.source == "greenhouse"))
    added = session.scalar(select(Job).where(Job.source == "lever"))
    logs = list(session.scalars(select(JobSyncLog).order_by(JobSyncLog.id)))
    assert summary.results[0].status == "error"
    assert summary.results[1].status == "success"
    assert kept.title == "Keep"
    assert kept.is_active is True
    assert added.title == "Added After Failure"
    assert session.scalar(select(Job).where(Job.source.is_(None))).is_matchable is True
    assert logs[-2].status == "error"
    assert logs[-2].provider == "greenhouse"
    assert logs[-2].fetched_count == 0
    assert logs[-2].inserted_count == 0
    assert SECRET not in (logs[-2].error_message or "")
    assert "body" not in (logs[-2].error_message or "")
    assert logs[-1].status == "success"
    assert logs[-1].provider == "lever"


def test_successful_import_writes_a_sync_log(session):
    _run(
        session,
        greenhouse={"acme": [_greenhouse(), _greenhouse(external_job_id="43", title="Second")]},
        lever={},
        boards=(BoardTarget("acme", None),),
        sites=(),
    )

    log = session.scalar(select(JobSyncLog))
    assert log.provider == "greenhouse"
    assert log.country == "xx"
    assert log.search_query == "acme"
    assert log.fetched_count == 2
    assert log.inserted_count == 2
    assert log.updated_count == 0
    assert log.skipped_count == 0
    assert log.status == "success"
    assert log.error_message is None


def test_jobs_missing_from_a_later_import_stay_active(session):
    _run(
        session,
        greenhouse={
            "acme": [
                _greenhouse(external_job_id="1", title="Stay"),
                _greenhouse(external_job_id="2", title="Also Stay"),
            ]
        },
        lever={},
        boards=(BoardTarget("acme", None),),
        sites=(),
    )
    _run(
        session,
        greenhouse={"acme": [_greenhouse(external_job_id="1", title="Stay Revised")]},
        lever={},
        boards=(BoardTarget("acme", None),),
        sites=(),
    )

    rows = {row.external_job_id: row for row in session.scalars(select(Job))}
    assert rows["acme:1"].title == "Stay Revised"
    assert rows["acme:1"].is_active is True
    assert rows["acme:2"].title == "Also Stay"
    assert rows["acme:2"].is_active is True
    assert session.scalar(select(func.count()).select_from(Job)) == 2


def test_the_per_board_cap_skips_the_rest(session):
    summary, _calls, _sleeps = _run(
        session,
        greenhouse={"acme": [_greenhouse(external_job_id="1"), _greenhouse(external_job_id="2", title="Second")]},
        lever={},
        limit=1,
        boards=(BoardTarget("acme", None),),
        sites=(),
    )

    assert summary.fetched == 2
    assert summary.inserted == 1
    assert summary.skipped == 1
    assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_limit_must_be_from_1_to_200():
    with pytest.raises(RuntimeError, match="1 to 200"):
        import_boards(commit=False, limit=0, greenhouse_boards=(), lever_sites=())
    with pytest.raises(RuntimeError, match="1 to 200"):
        import_boards(commit=False, limit=201, greenhouse_boards=(), lever_sites=())


def test_cli_requires_a_mode_and_dry_run_does_not_commit(capsys):
    with pytest.raises(SystemExit):
        main([])

    commits = []

    class FakeSession:
        def close(self):
            return None

        def commit(self):
            commits.append("commit")

    def run(**kwargs):
        assert kwargs["commit"] is False
        assert kwargs["limit"] == 200
        from services.board_import import BoardsSummary

        return BoardsSummary(results=(), wrote=False)

    import import_boards

    original = import_boards.import_boards
    import_boards.import_boards = run
    try:
        code = main(["--dry-run"], session_factory=FakeSession)
    finally:
        import_boards.import_boards = original

    output = capsys.readouterr().out
    assert code == 0
    assert commits == []
    assert "Mode: dry-run" in output
    assert "Database writes: none" in output
    assert "Fetched: 0" in output


class _QuietSession:
    def close(self):
        return None


def _cli(argv):
    """Run the CLI with a fake importer and record the arguments it receives."""
    seen = {}
    opened = []

    def run(**kwargs):
        seen.update(kwargs)
        from services.board_import import BoardsSummary

        return BoardsSummary(results=(), wrote=False)

    def open_session():
        opened.append("open")
        return _QuietSession()

    import import_boards as cli

    original = cli.import_boards
    cli.import_boards = run
    try:
        code = main(argv, session_factory=open_session)
    finally:
        cli.import_boards = original
    return code, seen, opened


def _allow_seven(monkeypatch):
    monkeypatch.setenv("GREENHOUSE_BOARDS", "northwindco,bluepeak,lumacloud")
    monkeypatch.setenv("LEVER_SITES", "orbitworks,tidewave,pinefield,examplecorp")


def test_default_cli_imports_every_allowlisted_board(monkeypatch):
    _allow_seven(monkeypatch)
    code, seen, opened = _cli(["--dry-run"])

    assert code == 0
    assert opened == ["open"]
    assert set(seen) == {"commit", "session", "limit"}
    assert seen["commit"] is False
    assert seen["limit"] == 200


def test_examplecorp_commit_imports_only_that_lever_board(monkeypatch):
    _allow_seven(monkeypatch)
    code, seen, opened = _cli(
        ["--commit", "--limit", "25", "--provider", "lever", "--board", "examplecorp"]
    )

    assert code == 0
    assert opened == ["open"]
    assert seen["commit"] is True
    assert seen["limit"] == 25
    assert seen["greenhouse_boards"] == ()
    assert [(item.token, item.display_name) for item in seen["lever_sites"]] == [("examplecorp", None)]


def test_greenhouse_dry_run_imports_only_the_selected_board(monkeypatch):
    monkeypatch.setenv("GREENHOUSE_BOARDS", "northwindco,bluepeak=Blue Peak Labs,lumacloud")
    monkeypatch.setenv("LEVER_SITES", "orbitworks,tidewave,pinefield,examplecorp")
    code, seen, _opened = _cli(["--dry-run", "--provider", "greenhouse", "--board", "bluepeak"])

    assert code == 0
    assert seen["commit"] is False
    assert seen["limit"] == 200
    assert [(item.token, item.display_name) for item in seen["greenhouse_boards"]] == [
        ("bluepeak", "Blue Peak Labs")
    ]
    assert seen["lever_sites"] == ()


def test_an_unknown_provider_is_rejected_before_the_database_opens(capsys):
    code, seen, opened = _cli(["--dry-run", "--provider", "adzuna", "--board", "examplecorp"])

    output = capsys.readouterr().out
    assert code == 1
    assert seen == {}
    assert opened == []
    assert "Database writes: none" in output
    assert "Error: Provider must be greenhouse or lever." in output


def test_a_board_outside_the_allowlist_is_rejected(monkeypatch, capsys):
    monkeypatch.setenv("GREENHOUSE_BOARDS", "northwindco,bluepeak,lumacloud")
    monkeypatch.setenv("LEVER_SITES", "orbitworks,tidewave,pinefield")
    code, seen, opened = _cli(["--commit", "--provider", "lever", "--board", "examplecorp"])

    output = capsys.readouterr().out
    assert code == 1
    assert seen == {}
    assert opened == []
    assert "Error: examplecorp is not on the lever allowlist." in output
    assert "Database writes: none" in output


@pytest.mark.parametrize(
    "argv",
    (
        ["--commit", "--provider", "lever"],
        ["--dry-run", "--board", "examplecorp"],
    ),
)
def test_provider_and_board_must_be_supplied_together(argv, capsys):
    code, seen, opened = _cli(argv)

    output = capsys.readouterr().out
    assert code == 1
    assert seen == {}
    assert opened == []
    assert "Error: Select both a provider and a board." in output
    assert "Database writes: none" in output


def _sqlite_factory():
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _commit_two_boards(fetch_greenhouse, mutate_session=None):
    """Run the real importer through the CLI for acme, then beta."""
    factory = _sqlite_factory()

    def open_session():
        db = factory()
        if mutate_session is not None:
            mutate_session(db)
        return db

    import import_boards as cli

    real = cli.import_boards

    def run(**kwargs):
        kwargs["greenhouse_boards"] = (BoardTarget("acme", None), BoardTarget("beta", None))
        kwargs["lever_sites"] = ()
        kwargs["fetch_greenhouse"] = fetch_greenhouse
        kwargs["fetch_lever"] = lambda *_args, **_kwargs: ()
        kwargs["sleep"] = lambda _seconds: None
        kwargs["now"] = lambda: WHEN
        return real(**kwargs)

    original = cli.import_boards
    cli.import_boards = run
    try:
        code = main(["--commit"], session_factory=open_session)
    finally:
        cli.import_boards = original
    saved = factory()
    try:
        rows = list(saved.scalars(select(Job).order_by(Job.id)))
    finally:
        saved.close()
    return code, rows


def test_a_later_board_failure_reports_partial_writes(capsys):
    def fetch_greenhouse(token, *, content=True, session=None):
        if token == "beta":
            raise RuntimeError("board failed")
        return [_greenhouse(external_job_id="1", title="Kept")]

    code, rows = _commit_two_boards(fetch_greenhouse)
    output = capsys.readouterr().out
    assert code == 1
    assert "Import status: partial" in output
    assert "Database writes: partial" in output
    assert "Database writes: none" not in output
    assert [row.external_job_id for row in rows] == ["acme:1"]
    assert [row.title for row in rows] == ["Kept"]


def test_ctrl_c_during_the_active_board_keeps_earlier_commits(capsys):
    def fetch_greenhouse(token, *, content=True, session=None):
        suffix = "1" if token == "acme" else "2"
        return [_greenhouse(external_job_id=suffix, title=token)]

    def interrupt_second_commit(db):
        original = db.commit
        state = {"commits": 0}

        def commit():
            state["commits"] += 1
            if state["commits"] >= 2:
                raise KeyboardInterrupt()
            return original()

        db.commit = commit

    code, rows = _commit_two_boards(fetch_greenhouse, interrupt_second_commit)
    captured = capsys.readouterr()
    output = captured.out
    error = captured.err
    assert code == 130
    assert "Import status: interrupted" in output
    assert "Database writes: partial" in output
    assert "Boards that already committed were kept." in output
    assert "Database writes: none" not in output
    assert "Traceback" not in error
    assert [row.external_job_id for row in rows] == ["acme:1"]


def test_an_unexpected_error_after_a_commit_reports_partial_writes(capsys):
    def fetch_greenhouse(token, *, content=True, session=None):
        suffix = "1" if token == "acme" else "9"
        return [_greenhouse(external_job_id=suffix, title=token)]

    def fail_second_lookup(db):
        original = db.scalars
        state = {"lookups": 0}

        def scalars(*args, **kwargs):
            state["lookups"] += 1
            if state["lookups"] > 1:
                raise RuntimeError("postgresql://user:secret-pass@db.internal/jobs")
            return original(*args, **kwargs)

        db.scalars = scalars

    code, rows = _commit_two_boards(fetch_greenhouse, fail_second_lookup)
    output = capsys.readouterr().out
    assert code == 1
    assert "Import status: partial" in output
    assert "Database writes: partial" in output
    assert "Database writes: none" not in output
    assert "could not be completed" in output
    assert "Fetched: 2" in output
    assert "postgresql://" not in output
    assert [row.external_job_id for row in rows] == ["acme:1"]


def test_allowlist_warnings_name_invalid_duplicate_blank_and_placeholder_entries(monkeypatch, capsys):
    monkeypatch.setenv(
        "GREENHOUSE_BOARDS",
        "acme, acme=Duplicate, bad token, , your_greenhouse_boards_here, beta",
    )
    monkeypatch.setenv("LEVER_SITES", "your_lever_sites_here")

    assert [item.token for item in get_greenhouse_boards()] == ["acme", "beta"]
    assert greenhouse_board_warnings() == (
        "Ignored duplicate Greenhouse board 'acme'.",
        "Ignored invalid Greenhouse board 'bad token'.",
        "Ignored a blank Greenhouse board entry.",
        "Ignored placeholder Greenhouse board entry.",
    )
    assert get_lever_sites() == ()
    assert lever_site_warnings() == ("Ignored placeholder Lever site configuration.",)

    code, seen, _opened = _cli(["--dry-run"])
    output = capsys.readouterr().out
    assert code == 0
    assert seen["commit"] is False
    assert "greenhouse_boards" not in seen
    assert "Warning: Ignored duplicate Greenhouse board 'acme'." in output
    assert "Warning: Ignored invalid Greenhouse board 'bad token'." in output
    assert "Warning: Ignored a blank Greenhouse board entry." in output
    assert "Warning: Ignored placeholder Greenhouse board entry." in output
    assert "Warning: Ignored placeholder Lever site configuration." in output
    assert "Database writes: none" in output


def test_empty_allowlists_stay_quiet_and_import_nothing(monkeypatch):
    monkeypatch.setenv("GREENHOUSE_BOARDS", "   ")
    monkeypatch.setenv("LEVER_SITES", "")
    assert get_greenhouse_boards() == ()
    assert get_lever_sites() == ()
    assert greenhouse_board_warnings() == ()
    assert lever_site_warnings() == ()


def test_a_database_write_failure_keeps_the_fetched_count(session):
    original = session.commit

    def fail_commit():
        raise RuntimeError("write failed")

    session.commit = fail_commit
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={"acme": [_greenhouse(), _greenhouse(external_job_id="43", title="Second")]},
            lever={},
            boards=(BoardTarget("acme", None),),
            sites=(),
        )
    finally:
        session.commit = original

    assert summary.failed == 1
    assert summary.results[0].status == "error"
    assert summary.results[0].fetched == 2
    assert summary.results[0].committed is False
    assert summary.results[0].wrote is False
    session.rollback()
    assert session.scalar(select(func.count()).select_from(Job)) == 0


def _failing_lookup(session, *, fail_on: int):
    original = session.scalars
    state = {"lookups": 0}

    def scalars(*args, **kwargs):
        state["lookups"] += 1
        if state["lookups"] == fail_on:
            raise RuntimeError("postgresql://user:secret-pass@db.internal/jobs")
        return original(*args, **kwargs)

    session.scalars = scalars
    return original


def test_a_lookup_failure_on_the_first_board_records_the_fetched_count(session):
    original = _failing_lookup(session, fail_on=1)
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={"acme": [_greenhouse(), _greenhouse(external_job_id="43", title="Second")]},
            lever={},
            boards=(BoardTarget("acme", None),),
            sites=(),
        )
    finally:
        session.scalars = original

    log = session.scalar(select(JobSyncLog))
    assert summary.results[0].status == "error"
    assert summary.results[0].fetched == 2
    assert summary.results[0].committed is False
    assert summary.results[0].error_message == "The board import could not be completed."
    assert "postgresql://" not in (summary.results[0].error_message or "")
    assert log.status == "error"
    assert log.fetched_count == 2
    assert log.inserted_count == 0
    assert log.error_message == "The board import could not be completed."
    assert "secret-pass" not in (log.error_message or "")
    assert session.scalar(select(func.count()).select_from(Job)) == 0


def test_a_lookup_failure_after_a_commit_keeps_the_earlier_board(session):
    original = _failing_lookup(session, fail_on=2)
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={
                "acme": [_greenhouse(external_job_id="1", title="Kept")],
                "beta": [_greenhouse(external_job_id="9", title="Not Stored"), _greenhouse(external_job_id="10", title="Also Not Stored")],
            },
            lever={},
            boards=(BoardTarget("acme", None), BoardTarget("beta", None)),
            sites=(),
        )
    finally:
        session.scalars = original

    logs = list(session.scalars(select(JobSyncLog).order_by(JobSyncLog.id)))
    rows = list(session.scalars(select(Job)))
    assert summary.results[0].committed is True
    assert summary.results[1].status == "error"
    assert summary.results[1].fetched == 2
    assert summary.results[1].committed is False
    assert [row.external_job_id for row in rows] == ["acme:1"]
    assert logs[-1].search_query == "beta"
    assert logs[-1].status == "error"
    assert logs[-1].fetched_count == 2
    assert "secret-pass" not in (logs[-1].error_message or "")


def test_a_write_failure_records_the_fetched_count_in_the_error_log(session):
    original = session.commit
    state = {"commits": 0}

    def commit():
        state["commits"] += 1
        if state["commits"] == 1:
            raise RuntimeError("postgresql://user:secret-pass@db.internal/jobs")
        return original()

    session.commit = commit
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={"acme": [_greenhouse(), _greenhouse(external_job_id="43", title="Second")]},
            lever={},
            boards=(BoardTarget("acme", None),),
            sites=(),
        )
    finally:
        session.commit = original

    log = session.scalar(select(JobSyncLog))
    assert summary.results[0].fetched == 2
    assert log.fetched_count == 2
    assert log.status == "error"
    assert log.error_message == "The board import could not be completed."
    assert "secret-pass" not in (log.error_message or "")
    assert session.scalar(select(func.count()).select_from(Job)) == 0


def test_a_dry_run_lookup_failure_writes_nothing(session):
    original = _failing_lookup(session, fail_on=1)
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={"acme": [_greenhouse(), _greenhouse(external_job_id="43", title="Second")]},
            lever={},
            boards=(BoardTarget("acme", None),),
            sites=(),
            commit=False,
        )
    finally:
        session.scalars = original

    result = summary.results[0]
    assert result.status == "error"
    assert result.fetched == 2
    assert result.failed == 1
    assert result.inserted == 0
    assert result.updated == 0
    assert result.wrote is False
    assert result.committed is False
    assert result.error_message == "The board import could not be completed."
    assert "secret-pass" not in (result.error_message or "")
    assert summary.wrote is False
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    assert session.scalar(select(func.count()).select_from(JobSyncLog)) == 0


def test_a_dry_run_first_board_lookup_failure_lets_later_boards_continue(session):
    original = _failing_lookup(session, fail_on=1)
    try:
        summary, calls, _sleeps = _run(
            session,
            greenhouse={
                "acme": [_greenhouse(external_job_id="1"), _greenhouse(external_job_id="2", title="Second")],
                "beta": [_greenhouse(external_job_id="9", title="Beta Role")],
            },
            lever={"acme": [_lever()]},
            commit=False,
        )
    finally:
        session.scalars = original

    assert [call[:2] for call in calls] == [("greenhouse", "acme"), ("greenhouse", "beta"), ("lever", "acme")]
    first, second, third = summary.results
    assert (first.provider, first.token, first.status, first.fetched, first.failed) == ("greenhouse", "acme", "error", 2, 1)
    assert first.error_message == "The board import could not be completed."
    assert (second.status, second.fetched, second.inserted, second.updated) == ("success", 1, 1, 0)
    assert (third.status, third.fetched, third.inserted, third.updated) == ("success", 1, 1, 0)
    assert all(item.committed is False and item.wrote is False for item in summary.results)
    assert summary.failed == 1
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    assert session.scalar(select(func.count()).select_from(JobSyncLog)) == 0


def test_a_dry_run_later_board_lookup_failure_keeps_the_earlier_result(session):
    session.add(_manual())
    _run(
        session,
        greenhouse={"acme": [_greenhouse(external_job_id="1", title="Stored")]},
        lever={},
        boards=(BoardTarget("acme", None),),
        sites=(),
    )
    before_jobs = [(row.id, row.external_job_id, row.title) for row in session.scalars(select(Job).order_by(Job.id))]
    before_logs = session.scalar(select(func.count()).select_from(JobSyncLog))

    original = _failing_lookup(session, fail_on=2)
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={
                "acme": [_greenhouse(external_job_id="1", title="Changed"), _greenhouse(external_job_id="5", title="New")],
                "beta": [_greenhouse(external_job_id="9"), _greenhouse(external_job_id="10")],
            },
            lever={},
            boards=(BoardTarget("acme", None), BoardTarget("beta", None)),
            sites=(),
            commit=False,
        )
    finally:
        session.scalars = original

    first, second = summary.results
    assert (first.status, first.fetched, first.inserted, first.updated) == ("success", 2, 1, 1)
    assert (second.status, second.fetched, second.failed) == ("error", 2, 1)
    assert second.error_message == "The board import could not be completed."
    after_jobs = [(row.id, row.external_job_id, row.title) for row in session.scalars(select(Job).order_by(Job.id))]
    assert after_jobs == before_jobs
    assert session.scalar(select(func.count()).select_from(JobSyncLog)) == before_logs


def test_a_dry_run_lookup_failure_adds_and_commits_nothing(session):
    original_lookup = _failing_lookup(session, fail_on=1)
    original_add, original_commit = session.add, session.commit
    writes = []
    session.add = lambda *args, **kwargs: writes.append("add")
    session.commit = lambda *args, **kwargs: writes.append("commit")
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={"acme": [_greenhouse()], "beta": [_greenhouse(external_job_id="7")]},
            lever={},
            boards=(BoardTarget("acme", None), BoardTarget("beta", None)),
            sites=(),
            commit=False,
        )
    finally:
        session.scalars = original_lookup
        session.add, session.commit = original_add, original_commit

    assert writes == []
    assert not session.new and not session.dirty and not session.deleted
    assert [item.status for item in summary.results] == ["error", "success"]
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    assert session.scalar(select(func.count()).select_from(JobSyncLog)) == 0


def test_a_dry_run_lookup_failure_rolls_the_session_back(session):
    events = []
    original_scalars, original_rollback = session.scalars, session.rollback
    state = {"lookups": 0}

    def scalars(*args, **kwargs):
        state["lookups"] += 1
        if state["lookups"] == 1:
            events.append("lookup failed")
            raise RuntimeError("postgresql://user:secret-pass@db.internal/jobs")
        events.append("lookup")
        return original_scalars(*args, **kwargs)

    def rollback():
        events.append("rollback")
        return original_rollback()

    session.scalars = scalars
    session.rollback = rollback
    try:
        summary, _calls, _sleeps = _run(
            session,
            greenhouse={"acme": [_greenhouse()], "beta": [_greenhouse(external_job_id="7")]},
            lever={},
            boards=(BoardTarget("acme", None), BoardTarget("beta", None)),
            sites=(),
            commit=False,
        )
    finally:
        session.scalars, session.rollback = original_scalars, original_rollback

    assert events[:2] == ["lookup failed", "rollback"]
    assert events[2:] == ["lookup", "rollback"]
    assert session.in_transaction() is False
    assert [item.status for item in summary.results] == ["error", "success"]


def test_ctrl_c_during_lookup_stays_an_interrupt(session):
    original = session.scalars

    def scalars(*_args, **_kwargs):
        raise KeyboardInterrupt()

    session.scalars = scalars
    try:
        with pytest.raises(ImportInterrupted):
            _run(
                session,
                greenhouse={"acme": [_greenhouse()]},
                lever={},
                boards=(BoardTarget("acme", None),),
                sites=(),
            )
    finally:
        session.scalars = original
    session.rollback()
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    assert session.scalar(select(func.count()).select_from(JobSyncLog)) == 0
