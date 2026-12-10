'''Coverage for `./swr dev init`.'''

from __future__ import annotations

import sqlite3
from pathlib import Path

from simpleworkreporter import db
from simpleworkreporter.cli.dev import build_dev_instance
from simpleworkreporter.settings import WorkerSettings

from tests.support import TempHomeTestCase, make_settings


class BuildDevInstanceTests(TempHomeTestCase):
    def setUp(self) -> None:
        super().setUp()
        # SWR_HOME acts as the "live" instance.
        self.live = Path(self.home_dir)
        live_settings = make_settings('none', passphrase='live-secret')
        live_settings.update(github_owners=['OregonSDC'])
        self.live_conf = live_settings.config_path.read_text()
        db.add_task('Live task', 'From the live database')
        self.target = self.live / 'dev'

    def test_copies_live_config_and_tasks_with_overrides(self) -> None:
        build_dev_instance(self.target, self.live, 5050)
        dev = WorkerSettings(self.target / 'worker.conf')
        self.assertEqual('worker@example.com', dev.manager_email)
        self.assertEqual('Test Manager', dev.manager_name)
        self.assertEqual(5050, dev.service_port)
        self.assertFalse(dev.use_https)
        self.assertTrue(dev.verify_passphrase(''))
        self.assertTrue(dev.report_subject.startswith('[DEV] '))
        self.assertEqual('smtp.example.test', dev.smtp.host)
        self.assertEqual(['OregonSDC'], dev.github_owners)
        conn = sqlite3.connect(self.target / 'tasks.db')
        tasks = [r[0] for r in conn.execute('SELECT task FROM tasks')]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        self.assertEqual(['Live task'], tasks)
        self.assertIn('commits', tables)

    def test_live_instance_is_untouched(self) -> None:
        build_dev_instance(self.target, self.live, 5050)
        self.assertEqual(self.live_conf, (self.live / 'worker.conf').read_text())
        self.assertEqual('manager@example.com', WorkerSettings().manager_email)

    def test_existing_instance_requires_force(self) -> None:
        build_dev_instance(self.target, self.live, 5050)
        with self.assertRaisesRegex(ValueError, '--force'):
            build_dev_instance(self.target, self.live, 5050)
        build_dev_instance(self.target, self.live, 5051, force=True)
        dev = WorkerSettings(self.target / 'worker.conf')
        self.assertEqual(5051, dev.service_port)
        self.assertEqual(1, dev.report_subject.count('[DEV]'))

    def test_source_without_config_is_rejected(self) -> None:
        empty = self.live / 'empty'
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, 'No worker.conf'):
            build_dev_instance(self.target, empty, 5050)

    def test_source_equal_to_target_is_rejected(self) -> None:
        self.target.mkdir()
        with self.assertRaisesRegex(ValueError, 'must not be'):
            build_dev_instance(self.target, self.target, 5050)

    def test_blank_instance_without_source(self) -> None:
        build_dev_instance(self.target, None, 5050)
        dev = WorkerSettings(self.target / 'worker.conf')
        self.assertFalse(dev.is_complete)
        self.assertEqual(5050, dev.service_port)
        self.assertTrue((self.target / 'tasks.db').exists())
