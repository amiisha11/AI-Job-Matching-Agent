"""Import Greenhouse and Lever boards. Writes happen only with --commit.

Preview the allowlisted boards, from the project root:

    .\\.venv\\Scripts\\python.exe backend\\import_boards.py --dry-run

Commit the same boards:

    .\\.venv\\Scripts\\python.exe backend\\import_boards.py --commit

Retry one allowlisted board:

    .\\.venv\\Scripts\\python.exe backend\\import_boards.py --commit --provider lever --board examplecorp

GREENHOUSE_BOARDS and LEVER_SITES name the public boards. An empty value
or a placeholder imports nothing. Omitting --provider and --board imports
every allowlisted board. This command does not run on a schedule.
"""

import argparse
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services.board_import import (
    DEFAULT_BOARD_LIMIT,
    BoardImportError,
    BoardsSummary,
    ImportInterrupted,
    import_boards,
)

_BOARD_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
_PROVIDERS = {"greenhouse", "lever"}


def main(argv: list[str] | None = None, session_factory=None) -> int:
    """Fetch the allowlist and print counts. Commit is never the default."""
    args = _parser().parse_args(argv)
    _print_allowlist_warnings()
    try:
        selected = _targeted_boards(args.provider, args.board)
    except ValueError as exc:
        print("Import status: failed")
        print("Database writes: none")
        print(f"Error: {exc}")
        return 1
    session = None
    try:
        if session_factory is None:
            from database import SessionLocal

            session_factory = SessionLocal
        session = session_factory()
        summary = import_boards(
            commit=args.commit,
            session=session,
            limit=args.limit,
            **(selected or {}),
        )
    except ImportInterrupted as interrupted:
        if session is not None:
            session.rollback()
        _print_interrupt(interrupted.results, args.commit)
        return 130
    except BoardImportError as err:
        _print_aborted(err.results, args.commit)
        return 1
    except KeyboardInterrupt:
        if session is not None:
            session.rollback()
        _print_interrupt((), args.commit)
        return 130
    except Exception:
        print("Import status: failed")
        print("Database writes: none")
        print("Error: The board import could not be completed.")
        return 1
    finally:
        if session is not None:
            session.close()
    _print_summary(summary, args.commit)
    return 0 if summary.failed == 0 else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import Greenhouse and Lever boards. Board tokens are public configuration."
    )
    parser.add_argument("--limit", type=int, default=DEFAULT_BOARD_LIMIT)
    parser.add_argument("--provider", help="Import one allowlisted provider. Requires --board.")
    parser.add_argument("--board", help="Import one allowlisted board token. Requires --provider.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--commit", action="store_true")
    return parser


def _targeted_boards(provider: str | None, board: str | None) -> dict | None:
    """Return one allowlisted board. None keeps the full configured allowlist."""
    if provider is None and board is None:
        return None
    if not provider or not board or not provider.strip() or not board.strip():
        raise ValueError("Select both a provider and a board.")
    provider_name = provider.strip()
    token = board.strip()
    if provider_name not in _PROVIDERS:
        raise ValueError("Provider must be greenhouse or lever.")
    if _BOARD_TOKEN.fullmatch(token) is None:
        raise ValueError("Board token is not valid.")
    from settings import get_greenhouse_boards, get_lever_sites

    if provider_name == "greenhouse":
        selected = tuple(item for item in get_greenhouse_boards() if item.token == token)
        if not selected:
            raise ValueError(f"{token} is not on the greenhouse allowlist.")
        return {"greenhouse_boards": selected, "lever_sites": ()}
    selected = tuple(item for item in get_lever_sites() if item.token == token)
    if not selected:
        raise ValueError(f"{token} is not on the lever allowlist.")
    return {"greenhouse_boards": (), "lever_sites": selected}


def _print_allowlist_warnings() -> None:
    from settings import greenhouse_board_warnings, lever_site_warnings

    for warning in greenhouse_board_warnings() + lever_site_warnings():
        print(f"Warning: {warning}")


def _database_writes(summary: BoardsSummary, *, commit: bool, complete: bool) -> str:
    """Distinguish no commits, a partial run, and a completed run."""
    committed = [item for item in summary.results if item.committed]
    if not commit or not committed:
        return "none"
    if not complete or summary.failed or len(committed) != len(summary.results):
        return "partial"
    return "yes" if summary.wrote else "none"


def _print_interrupt(results, commit: bool) -> None:
    summary = BoardsSummary(results=results, wrote=any(item.wrote for item in results))
    print("Import status: interrupted")
    print(f"Database writes: {_database_writes(summary, commit=commit, complete=False)}")
    if any(item.committed for item in results):
        print("Error: The import was interrupted. Boards that already committed were kept.")
    else:
        print("Error: The import was interrupted. The unfinished board was rolled back.")


def _print_aborted(results, commit: bool) -> None:
    summary = BoardsSummary(results=results, wrote=any(item.wrote for item in results))
    committed = any(item.committed for item in results)
    print(f"Import status: {'partial' if committed else 'failed'}")
    print(f"Database writes: {_database_writes(summary, commit=commit, complete=False)}")
    print("Error: The board import could not be completed.")


def _print_summary(summary, commit: bool) -> None:
    if summary.failed and any(item.committed for item in summary.results):
        status = "partial"
    elif summary.failed:
        status = "failed"
    else:
        status = "success"
    print(f"Import status: {status}")
    print(f"Mode: {'commit' if commit else 'dry-run'}")
    print(f"Database writes: {_database_writes(summary, commit=commit, complete=True)}")
    print(f"Fetched: {summary.fetched}")
    print(f"Inserted: {summary.inserted}")
    print(f"Updated: {summary.updated}")
    print(f"Skipped: {summary.skipped}")
    print(f"Failed: {summary.failed}")
    for result in summary.results:
        if result.status == "error":
            print(f"{result.provider} {result.token}: failed. {result.error_message}")
            continue
        print(
            f"{result.provider} {result.token}: fetched {result.fetched}, "
            f"inserted {result.inserted}, updated {result.updated}, skipped {result.skipped}"
        )


if __name__ == "__main__":
    raise SystemExit(main())
