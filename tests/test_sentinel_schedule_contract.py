"""Guard Sentinel schedule contract against accidental cadence regressions."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]

class SentinelScheduleContractTests(unittest.TestCase):
    def test_both_scanners_run_four_times_hourly_and_are_staggered(self):
        schedules = {}
        for label, path in (
            ("crypto", ".github/workflows/sentinel-hourly.yml"),
            ("stocks", ".github/workflows/sentinel-stocks.yml"),
        ):
            source = (ROOT / path).read_text(encoding="utf-8")
            match = re.search(r'cron:\\s*"([0-9,]+) \\* \\* \\* \\*"', source)
            self.assertIsNotNone(match, label)
            minutes = [int(x) for x in match.group(1).split(",")]
            self.assertEqual(len(minutes), 4)
            self.assertEqual(len(set(minutes)), 4)
            self.assertTrue(all(0 <= minute < 60 for minute in minutes))
            self.assertEqual(sorted(minutes), list(range(min(minutes), 60, 15)))
            self.assertIn("workflow_dispatch:", source)
            self.assertIn("X-EDGE-TOKEN", source)
            schedules[label] = set(minutes)
        self.assertFalse(schedules["crypto"] & schedules["stocks"])

if __name__ == "__main__":
    unittest.main()
