'''Tests for the vendored `credparser` module.'''

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from simpleworkreporter.credparser import (
    CredParser,
    DecodeFailure,
    InitFailure,
    UsageError,
)

# Fixed seed + strings produced by the original credparser package. Guards
# the on-disk format: a mismatch means every stored SMTP credential breaks.
# Several strings so multiple salts (and hash round counts) are covered.
FIXED_SEED = bytes(range(256)) * 4
GOLDEN_SIGNER = 'tester'
GOLDEN_STRINGS = (
    'fxyVRicDaZhfm17tX1RiCpzgTXY1r0EQfqsfMPPtSSkc0NimgSPrI1f0',
    'ei46tRxAKveZnYPLa3WeoQVUREE5SbuUKjGNsTu/vqEmoep8JJ6h5b0j',
    'HykoE5fOGBDZu0amUNeOiB+Evxd25FLXZMAJoWphYH02aF0PiAMIP/cq',
    'DO12znJKvi8ZaN8rYQ6DRvuo291B1KbJHp8xvTAI3MYZkgCyjV/4h/NN',
)


class CredParserTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.seed_path = Path(self._tmpdir.name) / '.credparser' / 'master.seed'

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def write_fixed_seed(self) -> None:
        self.seed_path.parent.mkdir(parents=True)
        self.seed_path.write_bytes(FIXED_SEED)


class FormatCompatibilityTests(CredParserTestCase):
    def test_decodes_string_from_original_package(self) -> None:
        self.write_fixed_seed()
        for golden in GOLDEN_STRINGS:
            with self.subTest(golden):
                creds = CredParser(
                    credentials=golden, signer=GOLDEN_SIGNER, seed_path=self.seed_path
                )
                self.assertEqual('svc-account', creds.username)
                self.assertEqual('p@ss:w0rd', creds.password)


class RoundTripTests(CredParserTestCase):
    def test_encoded_string_decodes_in_new_instance(self) -> None:
        encoded = CredParser(
            username='worker', password='secret', seed_path=self.seed_path
        ).credentials
        creds = CredParser(credentials=encoded, seed_path=self.seed_path)
        self.assertEqual('worker', creds.username)
        self.assertEqual('secret', creds.password)

    def test_max_length_username(self) -> None:
        username = 'u' * 255
        creds = CredParser(username=username, password='pw', seed_path=self.seed_path)
        self.assertEqual(username, creds.username)
        self.assertEqual('pw', creds.password)


class DecodeFailureTests(CredParserTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.encoded = CredParser(
            username='worker', password='secret',
            signer='alice', seed_path=self.seed_path,
        ).credentials

    def test_wrong_signer(self) -> None:
        with self.assertRaises(DecodeFailure):
            CredParser(credentials=self.encoded, signer='bob', seed_path=self.seed_path)

    def test_different_seed(self) -> None:
        self.seed_path.write_bytes(FIXED_SEED)
        with self.assertRaises(DecodeFailure):
            CredParser(credentials=self.encoded, signer='alice', seed_path=self.seed_path)

    def test_malformed_string(self) -> None:
        with self.assertRaises(DecodeFailure):
            CredParser(credentials='not-a-credential', seed_path=self.seed_path)


class SeedTests(CredParserTestCase):
    def test_decode_without_seed_raises_and_does_not_create(self) -> None:
        with self.assertRaises(InitFailure):
            CredParser(credentials=GOLDEN_STRINGS[0], seed_path=self.seed_path)
        self.assertFalse(self.seed_path.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_encode_creates_private_seed(self) -> None:
        CredParser(username='worker', password='secret', seed_path=self.seed_path)
        self.assertEqual(1024, self.seed_path.stat().st_size)
        self.assertEqual(0o600, stat.S_IMODE(self.seed_path.stat().st_mode))
        self.assertEqual(0o700, stat.S_IMODE(self.seed_path.parent.stat().st_mode))


class UsageErrorTests(CredParserTestCase):
    def test_invalid_arguments(self) -> None:
        cases = {
            'username without password': {'username': 'worker'},
            'password without username': {'password': 'secret'},
            'credentials with username': {
                'username': 'worker', 'password': 'secret', 'credentials': 'x',
            },
            'non-ascii username': {'username': 'wörker', 'password': 'secret'},
            'non-ascii password': {'username': 'worker', 'password': 'sécret'},
            'username over 255': {'username': 'u' * 256, 'password': 'secret'},
        }
        for label, kwargs in cases.items():
            with self.subTest(label), self.assertRaises(UsageError):
                CredParser(seed_path=self.seed_path, **kwargs)
        self.assertFalse(self.seed_path.exists())


if __name__ == '__main__':
    unittest.main()
