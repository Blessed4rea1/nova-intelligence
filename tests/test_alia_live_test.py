"""The live test must not open the real databases it watches."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nova_intelligence.alia.live_test import fingerprint


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "real.db"

    def test_never_opens_the_file(self):
        self.path.write_bytes(b"private")
        refuse = AssertionError("the file was opened")
        with patch("io.open", side_effect=refuse), \
                patch("builtins.open", side_effect=refuse), \
                patch("os.open", side_effect=refuse):
            fingerprint(self.path)

    def test_detects_changes(self):
        seen = [fingerprint(self.path)]
        self.path.write_bytes(b"one")
        os.utime(self.path, ns=(10**18, 10**18))
        seen.append(fingerprint(self.path))
        self.path.write_bytes(b"three")
        os.utime(self.path, ns=(10**18, 10**18))
        seen.append(fingerprint(self.path))  # size changed
        os.utime(self.path, ns=(2 * 10**18, 2 * 10**18))
        seen.append(fingerprint(self.path))  # only the time changed
        self.assertEqual(len(set(seen)), 4)
        self.assertEqual(fingerprint(self.path), seen[-1])


if __name__ == "__main__":
    unittest.main()
