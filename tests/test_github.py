'''Coverage for GitHub commit import, storage, and report integration.'''

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from simpleworkreporter import db, github
from simpleworkreporter.defs import SEND_LOCK_TABLE_SQL, TASK_TABLE_SQL
from simpleworkreporter.github import GitHubImportError, commit_groups, import_commits
from simpleworkreporter.mail import report_entries, send_pending_report
from simpleworkreporter.settings import WorkerSettings, parse_github_owners

from tests.support import TempHomeTestCase, WebTestCase, make_settings


def _epoch(year: int, month: int, day: int, hour: int = 12) -> int:
    return int(datetime(year, month, day, hour).timestamp())


def _commit(sha: str, repo: str, subject: str, stamp: int) -> db.Commit:
    return db.Commit(sha=sha, repo=repo, subject=subject, timestamp=stamp)


def _node(sha: str, message: str, committed: str, login: str = 'me') -> dict:
    return {'oid': sha, 'message': message, 'committedDate': committed,
            'author': {'user': {'login': login}}}


def _pr_data(prs: dict[str, list[dict]]) -> dict:
    return {
        'viewer': {'id': 'U1', 'login': 'me'},
        'search': {'nodes': [
            {'repository': {'nameWithOwner': repo},
             'commits': {'nodes': [{'commit': n} for n in nodes]}}
            for repo, nodes in prs.items()
        ]},
    }


def _repo(name: str, pushed: str, branches: list[list[dict]]) -> dict:
    return {'nameWithOwner': name, 'pushedAt': pushed, 'refs': {'nodes': [
        {'target': {'history': {'nodes': nodes}}} for nodes in branches
    ]}}


def _repo_page(repos: list[dict], next_cursor: str | None = None) -> dict:
    return {'repositoryOwner': {'repositories': {
        'pageInfo': {'hasNextPage': next_cursor is not None, 'endCursor': next_cursor},
        'nodes': repos,
    }}}


def _gh_result(data: dict, returncode: int = 0, stderr: str = '') -> MagicMock:
    return MagicMock(returncode=returncode, stdout=json.dumps({'data': data}), stderr=stderr)


def _fake_gh(prs: dict | None = None, *pages: dict) -> MagicMock:
    '''Return a subprocess.run mock answering the PR query, then repo pages in order.'''
    queue = list(pages) or [_repo_page([])]

    def run(cmd: list[str], **_: object) -> MagicMock:
        if any(arg.startswith('q=') for arg in cmd):
            return _gh_result(_pr_data(prs or {}))
        return _gh_result(queue.pop(0))

    return MagicMock(side_effect=run)


def _arg(cmd: list[str], name: str) -> str | None:
    return next((a.split('=', 1)[1] for a in cmd if a.startswith(f'{name}=')), None)


class CommitStorageTests(TempHomeTestCase):
    def test_add_commits_ignores_duplicate_shas(self) -> None:
        c = _commit('a1', 'OregonSDC/lib', 'First', _epoch(2026, 12, 1))
        self.assertEqual(1, db.add_commits([c]))
        self.assertEqual(0, db.add_commits([c]))
        self.assertEqual(1, len(db.unsent_commits()))

    def test_mark_sent_flags_commits_without_tasks(self) -> None:
        db.add_commits([_commit('a1', 'OregonSDC/lib', 'First', _epoch(2026, 12, 1))])
        db.mark_sent([], commit_shas=['a1'])
        self.assertEqual([], db.unsent_commits())

    def test_resent_import_does_not_unflag_sent_commit(self) -> None:
        c = _commit('a1', 'OregonSDC/lib', 'First', _epoch(2026, 12, 1))
        db.add_commits([c])
        db.mark_sent([], commit_shas=['a1'])
        db.add_commits([c])
        self.assertEqual([], db.unsent_commits())

    def test_existing_database_gains_commits_table(self) -> None:
        legacy = Path(self.home_dir) / 'legacy.db'
        conn = sqlite3.connect(legacy)
        conn.execute(TASK_TABLE_SQL)
        conn.execute(SEND_LOCK_TABLE_SQL)
        conn.commit()
        conn.close()
        db.initialize_database(legacy)
        conn = sqlite3.connect(legacy)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        self.assertIn('commits', tables)


class CommitGroupTests(TempHomeTestCase):
    def test_groups_by_repo_with_latest_date_and_ordered_subjects(self) -> None:
        groups = commit_groups([
            _commit('b222222ff', 'OregonSDC/lib', 'Second', _epoch(2026, 12, 3)),
            _commit('a111111ff', 'OregonSDC/lib', 'First', _epoch(2026, 12, 1)),
            _commit('c333333ff', 'OregonSDC/tools', 'Other', _epoch(2026, 12, 2)),
        ])
        by_title = {g.task: g for g in groups}
        lib = by_title['https://github.com/OregonSDC/lib']
        self.assertIn('https://github.com/OregonSDC/tools', by_title)
        self.assertEqual('(a111111) First\n(b222222) Second', lib.description)
        self.assertEqual('2026-12-03', lib.display_date)

    def test_report_entries_interleave_tasks_and_groups_by_date(self) -> None:
        task = db.Task(id=1, task='Manual', description='d',
                       timestamp=_epoch(2026, 12, 2), sent=None)
        entries = report_entries(
            [task],
            [_commit('a', 'OregonSDC/lib', 'x', _epoch(2026, 12, 3)),
             _commit('b', 'OregonSDC/old', 'y', _epoch(2026, 12, 1))],
        )
        self.assertEqual(
            ['https://github.com/OregonSDC/old', 'Manual', 'https://github.com/OregonSDC/lib'],
            [e.task for e in entries],
        )


class ImportCommitsTests(TempHomeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = make_settings('none')
        self.settings.github_owners = ['OregonSDC']

    def test_empty_owner_list_skips_gh(self) -> None:
        self.settings.github_owners = []
        with patch('simpleworkreporter.github.subprocess.run') as run:
            self.assertEqual(0, import_commits(self.settings))
        run.assert_not_called()

    def test_pr_commits_by_viewer_stored_with_subject_line_only(self) -> None:
        run = _fake_gh({'OregonSDC/lib': [
            _node('a1', 'Fix thing\n\nLong body', '2026-12-01T22:52:12Z'),
            _node('b2', 'Someone else', '2026-12-01T22:53:12Z', login='other'),
        ]})
        with patch('simpleworkreporter.github.subprocess.run', run):
            self.assertEqual(1, import_commits(self.settings))
        [stored] = db.unsent_commits()
        self.assertEqual(('a1', 'OregonSDC/lib', 'Fix thing'), (stored.sha, stored.repo, stored.subject))
        query = _arg(run.call_args_list[0].args[0], 'q')
        self.assertIn('author:@me', query)
        self.assertIn('user:OregonSDC', query)

    def test_branch_commits_stored_once_and_stale_repos_stop_paging(self) -> None:
        recent = datetime.now(timezone.utc).isoformat()
        merge = _node('m1', 'Merge pull request #2', recent)
        run = _fake_gh(
            None,
            _repo_page([_repo('OregonSDC/lib', recent, [[merge], [merge, _node('c3', 'Branch work', recent)]])],
                       next_cursor='page2'),
            _repo_page([_repo('OregonSDC/old', '2020-01-01T00:00:00Z', [[_node('x', 'Old', recent)]])],
                       next_cursor='page3'),
        )
        with patch('simpleworkreporter.github.subprocess.run', run):
            self.assertEqual(2, import_commits(self.settings))
        self.assertEqual({'m1', 'c3'}, {c.sha for c in db.unsent_commits()})
        self.assertEqual(3, run.call_count)
        cmds = [call.args[0] for call in run.call_args_list]
        self.assertEqual('U1', _arg(cmds[1], 'author'))
        self.assertEqual('page2', _arg(cmds[2], 'cursor'))

    def test_first_import_uses_initial_lookback(self) -> None:
        run = _fake_gh()
        with patch('simpleworkreporter.github.subprocess.run', run):
            import_commits(self.settings)
        since = (date.today() - timedelta(days=7)).isoformat()
        cmds = [call.args[0] for call in run.call_args_list]
        self.assertIn(f'updated:>={since}', _arg(cmds[0], 'q'))
        self.assertTrue(_arg(cmds[1], 'since').startswith(f'{since}T00:00:00'))

    def test_later_import_starts_from_latest_stored_minus_overlap(self) -> None:
        db.add_commits([_commit('a', 'OregonSDC/lib', 'x', _epoch(2026, 12, 5))])
        run = _fake_gh()
        with patch('simpleworkreporter.github.subprocess.run', run):
            import_commits(self.settings)
        self.assertIn('updated:>=2026-12-02', _arg(run.call_args_list[0].args[0], 'q'))

    def test_unknown_owner_raises(self) -> None:
        run = _fake_gh(None, {'repositoryOwner': None})
        with patch('simpleworkreporter.github.subprocess.run', run):
            with self.assertRaisesRegex(GitHubImportError, 'owner not found: OregonSDC'):
                import_commits(self.settings)

    def test_gh_nonzero_exit_raises_with_first_stderr_line(self) -> None:
        result = _gh_result({}, returncode=4, stderr='To get started with GitHub CLI, please run: gh auth login\nmore')
        with patch('simpleworkreporter.github.subprocess.run', return_value=result):
            with self.assertRaisesRegex(GitHubImportError, 'gh auth login'):
                import_commits(self.settings)

    def test_missing_gh_raises(self) -> None:
        with patch('simpleworkreporter.github.subprocess.run', side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(GitHubImportError, 'not found'):
                import_commits(self.settings)

    def test_timeout_raises(self) -> None:
        with patch('simpleworkreporter.github.subprocess.run',
                   side_effect=subprocess.TimeoutExpired('gh', 60)):
            with self.assertRaisesRegex(GitHubImportError, 'timed out'):
                import_commits(self.settings)

    def test_malformed_output_raises(self) -> None:
        bad = MagicMock(returncode=0, stdout='{"data": {"viewer": {}}}', stderr='')
        with patch('simpleworkreporter.github.subprocess.run', return_value=bad):
            with self.assertRaisesRegex(GitHubImportError, 'unexpected gh output'):
                import_commits(self.settings)


class SendWithCommitsTests(TempHomeTestCase):
    def test_commit_only_report_sends_and_flags_commits(self) -> None:
        db.add_commits([_commit('a1', 'OregonSDC/lib', 'Fix thing', _epoch(2026, 12, 1))])
        smtp = MagicMock()
        with patch('simpleworkreporter.mail.smtplib.SMTP') as smtp_class:
            smtp_class.return_value.__enter__.return_value = smtp
            count = send_pending_report(make_settings('none'))
        self.assertEqual(1, count)
        html = smtp.send_message.call_args.args[0].get_body(('html',)).get_content()
        self.assertIn('(<a href="https://github.com/OregonSDC/lib/commit/a1"', html)
        self.assertIn('>a1</a>) Fix thing', html)
        self.assertIn('https://github.com/OregonSDC/lib&nbsp;<a href="https://github.com/OregonSDC/lib"', html)
        text = smtp.send_message.call_args.args[0].get_body(('plain',)).get_content()
        self.assertIn('(a1) Fix thing', text)
        self.assertEqual([], db.unsent_commits())

    def test_cli_send_migrates_database_without_commits_table(self) -> None:
        from simpleworkreporter.cli.send import main as send_main

        make_settings('none')
        db.add_task('Manual', 'body')
        conn = sqlite3.connect(Path(self.home_dir) / 'tasks.db')
        conn.execute('DROP TABLE commits')
        conn.commit()
        conn.close()
        with (
            patch('simpleworkreporter.mail.smtplib.SMTP'),
            redirect_stdout(io.StringIO()),
        ):
            rc = send_main([])
        self.assertEqual(0, rc)
        self.assertEqual(0, db.count_unsent())

    def test_cli_send_reports_gh_failure_on_stderr_and_still_sends(self) -> None:
        from simpleworkreporter.cli.send import main as send_main

        make_settings('none')
        db.add_task('Manual', 'body')
        smtp = MagicMock()
        out, err = io.StringIO(), io.StringIO()
        with (
            patch('simpleworkreporter.cli.send.import_commits',
                  side_effect=GitHubImportError('gh not found on PATH')),
            patch('simpleworkreporter.mail.smtplib.SMTP') as smtp_class,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            smtp_class.return_value.__enter__.return_value = smtp
            rc = send_main([])
        self.assertEqual(0, rc)
        self.assertEqual('gh commit import failed: gh not found on PATH\n', err.getvalue())
        smtp.send_message.assert_called_once()


class OwnerSettingsTests(TempHomeTestCase):
    def test_parse_accepts_commas_and_spaces(self) -> None:
        self.assertEqual(['OregonSDC', 'na-parse'], parse_github_owners('OregonSDC, na-parse'))
        self.assertEqual([], parse_github_owners('  '))

    def test_parse_rejects_invalid_names(self) -> None:
        for bad in ('-lead', 'trail-', 'dou--ble', 'has/slash', 'x' * 40):
            with self.assertRaises(ValueError, msg=bad):
                parse_github_owners(bad)

    def test_update_round_trips_owners(self) -> None:
        settings = make_settings('none')
        settings.update(github_owners=['OregonSDC', 'na-parse'])
        self.assertEqual(['OregonSDC', 'na-parse'], WorkerSettings().github_owners)

    def test_invalid_stored_owners_disable_import(self) -> None:
        settings = make_settings('none')
        text = settings.config_path.read_text().replace('owners = \n', 'owners = bad--name\n')
        settings.config_path.write_text(text)
        self.assertEqual([], WorkerSettings().github_owners)

    def test_validate_form_omits_owners_when_field_absent(self) -> None:
        form = {
            'worker_name': 'W', 'worker_email': 'w@example.com',
            'manager_name': 'M', 'manager_email': 'm@example.com',
            'smtp_host': 'smtp.example.test', 'smtp_security': 'none', 'smtp_port': '25',
        }
        kwargs, _ = WorkerSettings.validate_form(form, existing_credentials=False)
        self.assertNotIn('github_owners', kwargs)
        kwargs, _ = WorkerSettings.validate_form(
            {**form, 'github_owners': 'OregonSDC'}, existing_credentials=False
        )
        self.assertEqual(['OregonSDC'], kwargs['github_owners'])
        kwargs, errors = WorkerSettings.validate_form(
            {**form, 'github_owners': 'bad--name'}, existing_credentials=False
        )
        self.assertIsNone(kwargs)
        self.assertIn('github_owners', errors)


class WebCommitTests(WebTestCase):
    def test_config_page_saves_owners(self) -> None:
        self.authenticate()
        rv = self.client.post('/config', data={
            'worker_name': 'Test Worker',
            'worker_email': 'worker@example.com',
            'manager_name': 'Test Manager',
            'manager_email': 'manager@example.com',
            'smtp_host': 'smtp.example.test',
            'smtp_security': 'starttls',
            'smtp_port': '587',
            'smtp_username': 'worker',
            'smtp_password': '',
            'github_owners': 'na-parse\nOregonSDC',
        })
        self.assertEqual(302, rv.status_code)
        self.assertEqual(['na-parse', 'OregonSDC'], self.settings.github_owners)
        self.assertIn(b'>na-parse\nOregonSDC</textarea>', self.client.get('/config').data)
    def setUp(self) -> None:
        super().setUp()
        self.authenticate()
        self.settings.github_owners = ['OregonSDC']

    def test_dashboard_shows_commit_group_and_import_button(self) -> None:
        db.add_commits([_commit('a1', 'OregonSDC/lib', 'Fix thing', _epoch(2026, 12, 1))])
        rv = self.client.get('/')
        self.assertIn(b'Fix thing', rv.data)
        self.assertIn(b'Import commits', rv.data)

    def test_import_button_failure_flashes_error(self) -> None:
        with patch.object(github.subprocess, 'run', side_effect=FileNotFoundError()):
            rv = self.client.post('/commits/import', follow_redirects=True)
        self.assertIn(b'Commit import failed', rv.data)

    def test_send_preview_imports_and_renders_commit_only_report(self) -> None:
        run = _fake_gh({'OregonSDC/lib': [_node('a1', 'Fix thing', '2026-12-01T22:52:12Z')]})
        with patch.object(github.subprocess, 'run', run):
            rv = self.client.get('/send')
        self.assertEqual(200, rv.status_code)
        self.assertIn(b'Fix thing', rv.data)
