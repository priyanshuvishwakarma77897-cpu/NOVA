"""One-shot database maintenance commands for NOVA."""

import argparse
import logging
import sys
from collections.abc import Sequence

from backend.app.core.config import settings
from backend.app.core.logging import initialize_logging
from backend.app.database.connection import SessionLocal
from backend.app.services.auth.login_rate_limit_maintenance import (
    DEFAULT_CLEANUP_BATCH_SIZE,
    cleanup_expired_login_rate_limits,
)


logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one-shot NOVA maintenance.")
    commands = parser.add_subparsers(dest="command", required=True)
    cleanup = commands.add_parser(
        "cleanup-login-rate-limits",
        help="Delete one bounded batch of expired login rate-limit rows.",
    )
    cleanup.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_CLEANUP_BATCH_SIZE,
        help="Maximum rows to delete (service limit: 1–5000).",
    )
    return parser


def run_login_rate_limit_cleanup(batch_size: int) -> int:
    """Run one cleanup batch and commit it in the owning transaction."""
    with SessionLocal.begin() as db:
        return cleanup_expired_login_rate_limits(db, batch_size=batch_size)


def main(argv: Sequence[str] | None = None) -> int:
    initialize_logging(settings.LOG_LEVEL)
    args = build_parser().parse_args(argv)
    if args.command != "cleanup-login-rate-limits":
        return 2

    try:
        deleted = run_login_rate_limit_cleanup(args.batch_size)
    except Exception as exc:
        logger.error(
            "Login rate-limit cleanup failed",
            extra={
                "event": "maintenance.login_rate_limits.failed",
                "exception_type": type(exc).__name__,
            },
        )
        print("Login rate-limit cleanup failed.", file=sys.stderr)
        return 1

    print(f"Deleted {deleted} expired login rate-limit records.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
