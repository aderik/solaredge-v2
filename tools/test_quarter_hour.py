"""Check the single-call quarter-hour reading that replaces the TOTAL and power polls."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parents[1] / "custom_components" / "solaredge_v2_test"))
from api import ApiError, quarter_hour_totals  # noqa: E402


class QuarterHourTotals(unittest.TestCase):
    start = datetime(2026, 11, 27, tzinfo=UTC)
    now = start + timedelta(hours=12)

    def point(self, minutes, value):
        return {"timestamp": (self.start + timedelta(minutes=minutes)).isoformat(), "value": value}

    def test_sums_wh_and_reports_latest_quarter_as_watts(self):
        series = {"unit": "WH", "values": [
            self.point(480, 25), self.point(495, None), self.point(510, 100), self.point(-15, 999),
        ]}
        total, (watts, stamp) = quarter_hour_totals(series, self.start, self.now)
        self.assertEqual(total, 125)
        self.assertEqual(watts, 400)
        self.assertEqual(stamp, (self.start + timedelta(minutes=510)).isoformat())

    def test_converts_kwh(self):
        total, (watts, _) = quarter_hour_totals(
            {"unit": "KWH", "values": [self.point(600, 0.5)]}, self.start, self.now
        )
        self.assertEqual((total, watts), (500, 2000))

    def test_no_samples_before_sunrise(self):
        self.assertEqual(quarter_hour_totals({"unit": "WH", "values": []}, self.start, self.now), (0, None))

    def test_rejects_malformed_series(self):
        with self.assertRaises(ApiError):
            quarter_hour_totals({"unit": "WH"}, self.start, self.now)


if __name__ == "__main__":
    unittest.main()
