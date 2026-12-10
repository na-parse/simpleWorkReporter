'''GitHub commit import via the gh CLI.'''

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from . import db
from .defs import (
    GH_BRANCH_COMMITS_QUERY,
    GH_IMPORT_TIMEOUT,
    GH_INITIAL_LOOKBACK_DAYS,
    GH_PR_COMMITS_QUERY,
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
    '''Fetch the authenticated user's commits on any branch and store new ones.

    No-op returning 0 when settings.github_owners is empty. Raises
    GitHubImportError on any gh failure; nothing is stored in that case.
    '''
    owners = settings.github_owners
    if not owners:
        return 0
    since = datetime.combine(_since_date(), time()).astimezone()
    logger.info('gh commit import starting owners=%s since=%s', owners, since.date())
    try:
        author_id, commits = _pr_commits(owners, since)
        for owner in owners:
            commits += _branch_commits(owner, author_id, since)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise GitHubImportError(f'unexpected gh output: {exc}') from exc
    unique = list({c.sha: c for c in commits}.values())
    inserted = db.add_commits(unique)
    logger.info(
        'gh commit import completed fetched=%s inserted=%s', len(unique), inserted
    )
    return inserted


def _since_date() -> date:
    latest = db.latest_commit_timestamp()
    if latest is None:
        return date.today() - timedelta(days=GH_INITIAL_LOOKBACK_DAYS)
    return datetime.fromtimestamp(latest).date() - timedelta(days=GH_SINCE_OVERLAP_DAYS)


def _pr_commits(owners: list[str], since: datetime) -> tuple[str, list[db.Commit]]:
    owner_terms = ' '.join(f'user:{owner}' for owner in owners)
    query = f'is:pr author:@me updated:>={since.date().isoformat()} {owner_terms}'
    data = _graphql(GH_PR_COMMITS_QUERY, q=query)
    login = data['viewer']['login']
    commits = []
    for pr in data['search']['nodes']:
        repo = pr['repository']['nameWithOwner']
        for node in pr['commits']['nodes']:
            user = node['commit']['author']['user']
            if user and user['login'] == login:
                commits.append(_commit_from_node(repo, node['commit']))
    return data['viewer']['id'], commits


def _branch_commits(owner: str, author_id: str, since: datetime) -> list[db.Commit]:
    commits: list[db.Commit] = []
    cursor = None
    while True:
        data = _graphql(
            GH_BRANCH_COMMITS_QUERY,
            owner=owner, author=author_id, since=since.isoformat(), cursor=cursor,
        )
        if data['repositoryOwner'] is None:
            raise GitHubImportError(f'GitHub owner not found: {owner}')
        repos = data['repositoryOwner']['repositories']
        for repo in repos['nodes']:
            if not repo['pushedAt'] or datetime.fromisoformat(repo['pushedAt']) < since:
                return commits
            for ref in repo['refs']['nodes']:
                for node in ref['target']['history']['nodes']:
                    commits.append(_commit_from_node(repo['nameWithOwner'], node))
        if not repos['pageInfo']['hasNextPage']:
            return commits
        cursor = repos['pageInfo']['endCursor']


def _graphql(query: str, **variables: str | None) -> dict:
    cmd = ['gh', 'api', 'graphql', '-f', f'query={query}']
    for name, value in variables.items():
        if value is not None:
            cmd += ['-f', f'{name}={value}']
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
    return json.loads(result.stdout)['data']


def _commit_from_node(repo: str, node: dict) -> db.Commit:
    message = node['message'].strip()
    return db.Commit(
        sha=node['oid'],
        repo=repo,
        subject=message.splitlines()[0] if message else '',
        timestamp=int(datetime.fromisoformat(node['committedDate']).timestamp()),
    )
