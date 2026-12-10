'''GitHub commit import via the gh CLI.'''

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import db
from .defs import (
    GH_IMPORT_TIMEOUT,
    GH_INITIAL_LOOKBACK_DAYS,
    GH_SEARCH_LIMIT,
    GH_SINCE_OVERLAP_DAYS,
)
from .settings import WorkerSettings


logger = logging.getLogger(__name__)


class GitHubImportError(RuntimeError):
    '''Raised when gh is missing, fails, or returns unusable output.'''


@dataclass(frozen=True)
class CommitGroup:
    '''Read-only report entry summarizing one repo's unsent commits.

    Exposes the same display fields as db.Task so report templates render
    both interchangeably.
    '''

    repo: str
    commits: tuple[db.Commit, ...]

    @property
    def timestamp(self) -> int:
        '''Return the newest commit timestamp (commits are oldest first).'''
        return self.commits[-1].timestamp

    @property
    def url(self) -> str:
        '''Return the repo's GitHub URL.'''
        return f'https://github.com/{self.repo}'

    @property
    def task(self) -> str:
        '''Return the repo URL as the entry title.'''
        return self.url

    @property
    def description(self) -> str:
        '''Return one "(short_sha) subject" line per commit.'''
        return '\n'.join(f'({c.sha[:7]}) {c.subject}' for c in self.commits)

    def commit_url(self, commit: db.Commit) -> str:
        '''Return the GitHub URL for one commit in this repo.'''
        return f'{self.url}/commit/{commit.sha}'

    @property
    def display_date(self) -> str:
        '''Return the date of the newest commit in the group.'''
        return db.timestamp_to_date(self.timestamp)


def commit_groups(commits: list[db.Commit]) -> list[CommitGroup]:
    '''Group commits by repo; commits oldest first, dated by newest commit.'''
    by_repo: dict[str, list[db.Commit]] = {}
    for commit in sorted(commits, key=lambda c: (c.timestamp, c.sha)):
        by_repo.setdefault(commit.repo, []).append(commit)
    return [
        CommitGroup(repo=repo, commits=tuple(items))
        for repo, items in by_repo.items()
    ]


def import_commits(settings: WorkerSettings) -> int:
    '''Fetch the authenticated user's commits and store new ones.

    No-op returning 0 when settings.github_owners is empty. Raises
    GitHubImportError on any gh failure; nothing is stored in that case.
    '''
    owners = settings.github_owners
    if not owners:
        return 0
    since = _since_date()
    cmd = [
        'gh', 'search', 'commits',
        '--author=@me',
        '--merge=false',
        '--committer-date', f'>={since.isoformat()}',
        '--limit', str(GH_SEARCH_LIMIT),
        '--json', 'sha,repository,commit',
    ]
    for owner in owners:
        cmd += ['--owner', owner]
    logger.info('gh commit import starting owners=%s since=%s', owners, since)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=GH_IMPORT_TIMEOUT
        )
    except FileNotFoundError as exc:
        raise GitHubImportError('gh not found on PATH') from exc
    except subprocess.TimeoutExpired as exc:
        raise GitHubImportError(f'gh timed out after {GH_IMPORT_TIMEOUT}s') from exc
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()
        raise GitHubImportError(
            detail[0] if detail else f'gh exited with status {result.returncode}'
        )
    try:
        commits = [_commit_from_row(row) for row in json.loads(result.stdout)]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise GitHubImportError(f'unexpected gh output: {exc}') from exc
    inserted = db.add_commits(commits)
    logger.info(
        'gh commit import completed fetched=%s inserted=%s', len(commits), inserted
    )
    return inserted


def _since_date() -> date:
    latest = db.latest_commit_timestamp()
    if latest is None:
        return date.today() - timedelta(days=GH_INITIAL_LOOKBACK_DAYS)
    return datetime.fromtimestamp(latest).date() - timedelta(days=GH_SINCE_OVERLAP_DAYS)


def _commit_from_row(row: dict) -> db.Commit:
    commit = row['commit']
    message = commit['message'].strip()
    return db.Commit(
        sha=row['sha'],
        repo=row['repository']['fullName'],
        subject=message.splitlines()[0] if message else '',
        timestamp=int(datetime.fromisoformat(commit['committer']['date']).timestamp()),
    )
