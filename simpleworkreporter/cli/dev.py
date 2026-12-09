'''Build a throwaway development instance.'''

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

from .. import db
from ..defs import (
    CONFIG_FILENAME,
    DATABASE_FILENAME,
    DEV_HOME_PATH,
    DEV_SERVICE_PORT,
    DEV_SUBJECT_PREFIX,
)
from ..settings import WorkerSettings


def main(argv: list[str] | None = None) -> int:
    '''Run development instance commands.'''
    parser = argparse.ArgumentParser(
        prog='swr dev',
        description='Development instance tools. A subcommand is required.',
    )
    subparsers = parser.add_subparsers(dest='command', metavar='COMMAND')
    init_parser = subparsers.add_parser(
        'init',
        help=f'build a dev instance at {DEV_HOME_PATH}',
        description=(
            f'Build a dev instance at {DEV_HOME_PATH}. With --from, copy '
            'worker.conf and tasks.db from a live data directory (read only). '
            'Always sends reports to the worker only, uses HTTP on its own '
            'port, clears the access passphrase, and prefixes the subject '
            f'with {DEV_SUBJECT_PREFIX.strip()}.'
        ),
    )
    init_parser.add_argument(
        '--from', dest='source', type=Path, metavar='DIR',
        help='live data directory to copy from (e.g. ~/.simpleWorkReporter)',
    )
    init_parser.add_argument(
        '--port', type=int, default=DEV_SERVICE_PORT,
        help=f'dev service port (default {DEV_SERVICE_PORT})',
    )
    init_parser.add_argument(
        '--force', action='store_true',
        help='delete an existing dev instance first',
    )
    args = parser.parse_args(argv)
    if args.command != 'init':
        parser.print_help()
        return 2
    try:
        build_dev_instance(DEV_HOME_PATH, args.source, args.port, force=args.force)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    settings = WorkerSettings(DEV_HOME_PATH / CONFIG_FILENAME)
    _print_next_steps(DEV_HOME_PATH, args.port, complete=settings.is_complete)
    return 0


def build_dev_instance(
    target: Path, source: Path | None, port: int, *, force: bool = False
) -> None:
    '''Create the dev data directory, optionally copying from a live one.'''
    if source is not None:
        source = source.expanduser().resolve()
        if source == target.resolve():
            raise ValueError('--from must not be the dev instance itself.')
        if not (source / CONFIG_FILENAME).is_file():
            raise ValueError(f'No {CONFIG_FILENAME} found in {source}.')
    if target.exists():
        if not force:
            raise ValueError(
                f'Dev instance already exists at {target}. Use --force to rebuild it.'
            )
        shutil.rmtree(target)
    target.mkdir(parents=True)

    if source is not None:
        shutil.copy2(source / CONFIG_FILENAME, target / CONFIG_FILENAME)
        live_db = source / DATABASE_FILENAME
        if live_db.is_file():
            _copy_database(live_db, target / DATABASE_FILENAME)
    db.initialize_database(target / DATABASE_FILENAME)

    settings = WorkerSettings(target / CONFIG_FILENAME)
    subject = settings.report_subject
    if not subject.startswith(DEV_SUBJECT_PREFIX):
        subject = DEV_SUBJECT_PREFIX + subject
    settings.update(
        manager_email=settings.worker_email,
        report_subject=subject,
        service_port=port,
        use_https=False,
        access_passphrase='',
    )


def _copy_database(source: Path, dest: Path) -> None:
    # Backup API gives a consistent copy even while the live server writes.
    src = sqlite3.connect(f'file:{source}?mode=ro', uri=True)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _print_next_steps(target: Path, port: int, *, complete: bool) -> None:
    env = f'SWR_HOME={target}'
    print(f'Dev instance ready at {target}')
    if not complete:
        print('Configuration is incomplete. Run setup first; keep the manager')
        print('address set to your own email:')
        print(f'  {env} ./swr setup')
    print('Commands:')
    print(f'  {env} ./swr start --bind 127.0.0.1    # http://localhost:{port}/')
    print(f'  {env} ./swr send')
    print(f'  {env} ./swr db demo        # optional sample tasks')
