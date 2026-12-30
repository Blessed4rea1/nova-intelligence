"""docs/TESTING.md lists every file of NOVA and every test, so that nothing goes untested unseen."""
import re
import unittest
from pathlib import Path

TOP = Path(__file__).resolve().parent.parent
MAP = TOP / "docs" / "TESTING.md"


class TestMap(unittest.TestCase):
    def setUp(self):
        rows = MAP.read_text(encoding="utf-8").split("## Each part")[1].split("## What they")[0]
        self.rows = [line.split("|")[1:4] for line in rows.splitlines() if line.startswith("| ")][1:]
        self.whole = MAP.read_text(encoding="utf-8").split("## Each part")[0]

    def test_every_file_is_listed_once(self):
        listed = [name for _, files, _ in self.rows for name in re.findall(r"`([\w/]+\.py)`", files)]
        package = TOP / "nova_intelligence"
        self.assertEqual(sorted(listed), sorted(
            path.relative_to(package).as_posix() for path in package.rglob("*.py")))

    def test_every_test_is_listed_and_every_part_has_one(self):
        named = set(re.findall(r"`(test_\w+)`", self.whole))
        for part, _, tests in self.rows:
            found = set(re.findall(r"`(test_\w+)`", tests))
            self.assertTrue(found, part)
            named |= found
        self.assertEqual(named, {path.stem for path in (TOP / "tests").glob("test_*.py")})


if __name__ == "__main__":
    unittest.main()
