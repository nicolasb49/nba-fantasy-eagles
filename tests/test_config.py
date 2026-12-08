import os
from contextlib import chdir
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from foundation.config import Manager, manager


class ManagerConfigTests(unittest.TestCase):
    def test_reads_team_identity_from_dotenv_and_environment(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            Path(".env").write_text(
                "FANTASY_LEAGUE_ID=123\nFANTASY_TEAM_ID=4\nFANTASY_SEASON=2028\n"
            )
            with patch.dict(os.environ, {"FANTASY_TEAM_ID": "7"}, clear=True):
                self.assertEqual(manager(), Manager(123, 7, 2028))

    def test_missing_identity_keeps_existing_setup_defaults(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(manager(), Manager(1099215579, 5, 2027))

    def test_rejects_empty_or_nonpositive_identity(self):
        for value in ("", "0", "not-a-number"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory, chdir(directory):
                Path(".env").write_text(f"FANTASY_LEAGUE_ID={value}\n")
                with patch.dict(os.environ, {}, clear=True):
                    with self.assertRaisesRegex(ValueError, "FANTASY_LEAGUE_ID"):
                        manager()


if __name__ == "__main__":
    unittest.main()
