"""Manual local tracker commands. No application submission."""

import argparse
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing

import httpx

from job_scout import storage
from job_scout.sheets import google
from job_scout.sheets.plan import Action
from job_scout.sheets.reconcile import reconcile
from job_scout.sheets.sync import state_for, sync
from job_scout.sheets.workbook import Book


def main(argv: Sequence[str], *, daily_only: bool = False) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_scout sheets")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("auth")
    commands.add_parser("status")
    history = commands.add_parser("reconcile")
    history.add_argument("--save-local", action="store_true")
    run = commands.add_parser("sync")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--approve")
    run.add_argument(
        "--snapshot",
        action="store_true",
        help="Preview private/sheets/inspect.json offline",
    )
    action = run.add_mutually_exclusive_group()
    action.add_argument("--applied", type=int)
    action.add_argument("--link", type=int)
    run.add_argument("--row", type=int)
    run.add_argument("--date")
    run.add_argument("--cv")
    run.add_argument("--track")
    args = parser.parse_args(argv)
    try:
        key = google.config()
        with httpx.Client(timeout=45, follow_redirects=False) as client:
            api = google.Google(key, client)
            if args.command == "auth":
                api.token(authorize=True)
                tracker = Book(api.request(), key)
                print(f"Authorized. Dashboard applications {tracker.total}. No writes.")
                return 0
            if args.command == "reconcile":
                records = Book(api.request(), key).records
                if args.save_local:
                    with storage.database() as local:
                        print(reconcile(local, records, key, True))
                else:
                    with closing(
                        sqlite3.connect(
                            storage.DATABASE.resolve().as_uri() + "?mode=ro", uri=True
                        )
                    ) as preview:
                        preview.row_factory = sqlite3.Row
                        print(reconcile(preview, records, key))
                return 0
            with storage.database() as db:
                if args.command == "status":
                    state = state_for(db, key)
                    print(
                        f"Local token present {(google.ROOT / 'token.json').is_file()} | initialized {bool(state)} | leads {len(state.get('leads', {}))} | applications linked {len(state.get('links', {}))} | unresolved write {(google.ROOT / 'pending.json').exists()}"
                    )
                    return 0
                intent = None
                if args.applied is not None:
                    if (
                        not all([args.date, args.cv, args.track])
                        or args.row is not None
                    ):
                        raise ValueError(
                            "Submission requires --date YYYY-MM-DD --cv ID --track LABEL."
                        )
                    intent = Action(args.applied, None, args.date, args.cv, args.track)
                elif args.link is not None:
                    if not args.row or any([args.date, args.cv, args.track]):
                        raise ValueError("Link requires --row NUMBER only.")
                    intent = Action(args.link, args.row)
                elif any([args.date, args.cv, args.track, args.row]):
                    raise ValueError("Choose --link or --applied.")
                if args.snapshot and not args.dry_run:
                    raise ValueError("--snapshot requires --dry-run.")
                print(
                    sync(
                        db,
                        key,
                        None if args.snapshot else api,
                        dry=args.dry_run,
                        approval=args.approve,
                        action=intent,
                        snapshot=google.read("inspect.json") if args.snapshot else None,
                        daily_only=daily_only,
                    )
                )
                return 0
    except (
        OSError,
        sqlite3.Error,
        httpx.HTTPError,
        KeyError,
        TypeError,
        IndexError,
    ) as exc:
        print(
            f"Sheets unavailable ({type(exc).__name__}). Check local setup and sync status.",
            file=sys.stderr,
        )
    except ValueError as exc:
        print(f"Sheets: {exc}", file=sys.stderr)
    return 1
