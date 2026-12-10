'''Application-wide constants and default values.

Must remain dependency-free with respect to other simpleworkreporter modules.
'''

from __future__ import annotations

from pathlib import Path

# =============================================================================
# Application Identity
# =============================================================================

APP_NAME = 'simpleWorkReporter'
ENV_HOME = 'SWR_HOME'
LOG_NAMESPACE = 'simpleworkreporter'


# =============================================================================
# Filesystem Defaults
# =============================================================================

DEFAULT_DIR_NAME = '.simpleWorkReporter'
CONFIG_FILENAME = 'worker.conf'
DATABASE_FILENAME = 'tasks.db'
SSL_CERT_FILENAME = 'cert.pem'
SSL_KEY_FILENAME = 'key.pem'
SEED_DIR_NAME = '.credparser'
SEED_FILENAME = 'swr.master.seed'

DEMO_FIXTURE_PATH = (
    Path(__file__).resolve().parents[1] / 'fixtures' / 'demo_tasks.json'
)

# Throwaway instance built by `./swr dev init`; gitignored.
DEV_HOME_PATH = Path(__file__).resolve().parents[1] / '.swr-dev'
DEV_SERVICE_PORT = 5050
DEV_SUBJECT_PREFIX = '[DEV] '


# =============================================================================
# Web Service Defaults
# =============================================================================

DEFAULT_SERVICE_PORT = 5000

# 0.0.0.0 keeps the service LAN-reachable.
DEFAULT_BIND_HOST = '0.0.0.0'

AVAILABLE_THEMES = (
    'basic',
    'light-green',
    'solarized',
    'gruvbox-light',
    'catppuccin-latte',
    'github-light',
    'everforest-light',
    'ayu-light',
    'papercolor-light',
    'dark',
    'dark-blue',
    'solarized-dark',
    'nord',
    'tokyo-night',
    'github-dark',
    'one-dark',
    'ayu-dark',
    'papercolor-dark',
    'gruvbox',
    'dracula',
    'monokai',
    'catppuccin-mocha',
    'rose-pine',
    'everforest-dark',
    'kanagawa',
    'palenight',
    'cobalt2',
)

DEFAULT_THEME = 'basic'


# =============================================================================
# SMTP Delivery
# =============================================================================

# Default port per security mode; doubles as the canonical mode allow-list.
SMTP_SECURITY_DEFAULT_PORTS = {
    'starttls': 587,
    'smtps': 465,
    'none': 25,
}

SMTP_SECURITY_DEFAULT = 'starttls'

# Aliases accepted when normalizing user-supplied security mode strings.
SMTP_SECURITY_ALIASES = {
    '': 'starttls',
    'tls': 'starttls',
    'start_tls': 'starttls',
    'ssl': 'smtps',
    'implicit_tls': 'smtps',
    'implicit': 'smtps',
    'smtp_ssl': 'smtps',
    'plain': 'none',
    'no_tls': 'none',
    'none': 'none',
}

SMTP_SECURITY_LABELS = {
    'starttls': 'STARTTLS',
    'smtps': 'Implicit TLS / SMTPS',
    'none': 'None / plain SMTP',
}

SMTP_CONNECT_TIMEOUT = 30


# =============================================================================
# Mail Report Strings
# =============================================================================

EMAIL_SUBJECT_DEFAULT = 'Work Summary Report for %w% : %d%'
REPORT_NO_ENTRIES_LABEL = 'No entries'

# Template tokens recognized in the report email subject. Substituted at
# send time by mail.render_subject() from the active WorkerSettings and
# the computed task date range.
SUBJECT_TOKEN_WORKER = '%w%'
SUBJECT_TOKEN_MANAGER = '%m%'
SUBJECT_TOKEN_DATES = '%d%'


# =============================================================================
# Task Database
# =============================================================================

TASK_TABLE_SQL = '''
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task TEXT NOT NULL,
        description TEXT NOT NULL,
        timestamp INTEGER NOT NULL,
        sent INTEGER
    )
'''

# Single-row mutex enforced via the CHECK constraint. acquired_at is the
# epoch claim time (NULL when free); claims older than
# SEND_LOCK_STALE_SECONDS are taken over automatically so a crashed
# sender cannot lock the operation forever.
SEND_LOCK_TABLE_SQL = '''
    CREATE TABLE IF NOT EXISTS send_lock (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        acquired_at INTEGER
    )
'''
SEND_LOCK_SEED_SQL = (
    'INSERT OR IGNORE INTO send_lock (id, acquired_at) VALUES (1, NULL)'
)
SEND_LOCK_STALE_SECONDS = 300

# Imported GitHub commits, keyed by SHA so re-imports are idempotent.
# timestamp is the committer date; repo is the full owner/name.
COMMIT_TABLE_SQL = '''
    CREATE TABLE IF NOT EXISTS commits (
        sha TEXT PRIMARY KEY,
        repo TEXT NOT NULL,
        subject TEXT NOT NULL,
        timestamp INTEGER NOT NULL,
        sent INTEGER
    )
'''

# Time-of-day applied to back-dated entries so same-date entries collapse to
# a single sortable instant.
DEFAULT_BACKDATED_TIME = (12, 0, 1)


# =============================================================================
# GitHub Commit Import
# =============================================================================

GH_IMPORT_TIMEOUT = 60

# First import (no stored commits) looks back this many days.
GH_INITIAL_LOOKBACK_DAYS = 7

# Later imports re-query from the newest stored commit minus this overlap
# to absorb push lag and timezone edges; SHA dedup drops repeats.
GH_SINCE_OVERLAP_DAYS = 1

# Every commit in the viewer's PRs updated since the import date, so work
# on branches deleted after merge is still found. $q is built by the caller.
GH_PR_COMMITS_QUERY = '''
query($q: String!) {
  viewer { id login }
  search(type: ISSUE, query: $q, first: 100) {
    nodes { ... on PullRequest {
      repository { nameWithOwner }
      commits(first: 100) { nodes { commit {
        oid message committedDate author { user { login } }
      } } }
    } }
  }
}
'''

# One page of an owner's repos, most recently pushed first, with the
# author's commits since the import date on each of the 100 newest branches.
GH_BRANCH_COMMITS_QUERY = '''
query($owner: String!, $author: ID!, $since: GitTimestamp!, $cursor: String) {
  repositoryOwner(login: $owner) {
    repositories(first: 20, after: $cursor, orderBy: {field: PUSHED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner pushedAt
        refs(refPrefix: "refs/heads/", first: 100,
             orderBy: {field: TAG_COMMIT_DATE, direction: DESC}) {
          nodes { target { ... on Commit {
            history(first: 100, since: $since, author: {id: $author}) {
              nodes { oid message committedDate }
            }
          } } }
        }
      }
    }
  }
}
'''


# =============================================================================
# Access Control / Crypto
# =============================================================================

PBKDF2_PREFIX = 'pbkdf2_sha256'
PBKDF2_ITERATIONS = 260_000
SESSION_SECRET_BYTES = 32


# =============================================================================
# Self-Signed TLS Certificate
# =============================================================================

CERT_KEY_SIZE = 4096
CERT_VALID_DAYS = 2920
CERT_ORG_NAME = 'simpleWorkReporter'
CERT_ORG_UNIT = 'SelfSignForFlask'


# =============================================================================
# Logging
# =============================================================================

DEFAULT_LOG_LEVEL = 'INFO'
LOG_LEVEL_ENV_VAR = 'SWR_LOG_LEVEL'

LOG_FORMAT = '%(asctime)s %(levelname)s %(name)s: %(message)s'
LOG_DATE_FORMAT = '%Y-%m-%d %H:%M:%S'

# Werkzeug already embeds its own timestamp, so we render only the message.
WERKZEUG_LOG_FORMAT = '%(message)s'


