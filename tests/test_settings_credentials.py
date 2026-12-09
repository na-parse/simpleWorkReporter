'''Tests for SMTP credential storage in `WorkerSettings`.'''

from __future__ import annotations

import unittest

from simpleworkreporter import paths
from simpleworkreporter.settings import WorkerSettings
from tests.support import TempHomeTestCase, make_settings


class StoredCredentialTests(TempHomeTestCase):
    def test_credentials_use_swr_seed(self) -> None:
        make_settings()
        self.assertTrue(paths.seed_path().exists())
        self.assertEqual('secret', WorkerSettings().smtp.password)

    def test_missing_seed_loads_without_credentials(self) -> None:
        make_settings()
        paths.seed_path().unlink()
        settings = WorkerSettings()
        self.assertIsNone(settings.smtp.credentials)
        self.assertEqual('', settings.smtp.password)


if __name__ == '__main__':
    unittest.main()
