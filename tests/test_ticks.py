import unittest
from datetime import datetime, timezone

from hddlist.ticks import (
    datetime_to_ticks,
    ticks_to_datetime,
    utcnow_ticks,
)


class TicksTests(unittest.TestCase):
    def test_epoch_reference(self):
        # 1970-01-01 UTC == 621355968000000000 tick-uri .NET
        ticks = datetime_to_ticks(datetime(1970, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(ticks, 621_355_968_000_000_000)

    def test_roundtrip(self):
        value = datetime(2025, 6, 15, 10, 30, 59, 123456, tzinfo=timezone.utc)
        self.assertEqual(ticks_to_datetime(datetime_to_ticks(value)), value)

    def test_utcnow_is_recent(self):
        before = datetime.now(timezone.utc)
        now_value = ticks_to_datetime(utcnow_ticks())
        after = datetime.now(timezone.utc)
        self.assertLessEqual(before, now_value)
        self.assertLessEqual(now_value, after)


if __name__ == "__main__":
    unittest.main()
