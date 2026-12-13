import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from ml_service.price_history import LocalPrices, PriceIndex

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def offer(i, **fields):
    return {
        "source": "site",
        "offer_id": str(i),
        "price": 11_000_000,
        "latitude": 55.75,
        "longitude": 37.61,
        "area_total": 55,
        "rooms": 2,
        "floor": i,
        "parsed_at": START.isoformat(),
        **fields,
    }


class PriceIndexTests(unittest.TestCase):
    def setUp(self):
        self.rows = [offer(i) for i in (1, 2, 3)]
        self.index = PriceIndex("moscow", pd.DataFrame(self.rows))

    def lookup(self, day=1, **kwargs):
        return self.index.lookup(55.75, 37.61, 50, 2, START + day * DAY, **kwargs)

    def test_strict_as_of_and_closure(self):
        self.assertEqual(self.lookup(0), LocalPrices())
        self.assertEqual(self.lookup(61), LocalPrices())
        for i in (1, 2):
            self.index.observe("site", i, START + 4 * DAY, None, True)
            self.index.observe("site", i, START + 2 * DAY, 12_100_000, False)
            self.index.observe_record(
                dict(offer(i), price=12_100_000, checked_at=(START + 2 * DAY).isoformat())
            )
        self.assertEqual(self.lookup(2), self.lookup(1))
        self.assertEqual(self.lookup(3).count, 3)
        self.assertEqual(self.lookup(3).repriced, 2)
        self.assertAlmostEqual(self.lookup(3).latest / self.lookup(3).initial, 1.1)
        self.assertEqual(self.lookup(4), self.lookup(3))
        self.assertEqual(self.lookup(5), LocalPrices())

    def test_target_duplicates_and_invalid_rows(self):
        rows = self.rows[:2] + [
            offer(4, area_total=50),
            offer(5, floor=1, source="other"),
            offer(6, is_share=1),
            offer(7, is_closed=1),
            offer(8, latitude=55.8),
            offer(9, description="Продам комнату в общежитии"),
            offer(10, price=500),
            offer(11, last_checked_at=(START + DAY).isoformat()),
        ]
        self.index = PriceIndex("moscow", pd.DataFrame(rows))
        self.assertEqual(self.lookup(), LocalPrices())
        self.assertEqual(self.lookup(2).count, 3)

    def test_other_sources_and_outliers(self):
        for i in (1, 2, 3):
            self.index.observe("other", i, START + DAY, 10_000_000, False)
            self.index.observe("site", i, START + DAY, 25_000_000, False)
        self.assertEqual(self.lookup(2), self.lookup(1))
        self.assertEqual(self.lookup(2).repriced, 0)
        self.assertEqual(self.index.lookup(55.75, 37.61, 55, 2, START + DAY), LocalPrices())

    def test_unsorted_snapshot_and_malformed_price(self):
        later = offer(1, price=12_000_000, parsed_at=(START + 3 * DAY).isoformat())
        rows = [later, offer(4, price="bad"), *self.rows]
        self.index = PriceIndex("moscow", pd.DataFrame(rows))
        self.assertEqual(self.lookup(2).count, 3)
        self.assertEqual(self.lookup(2).repriced, 0)
        self.assertEqual(self.lookup(4).repriced, 1)

    def test_limit_and_floor(self):
        rows = [offer(i, price=11_000_000 if i < 7 else 14_000_000) for i in range(1, 13)]
        self.index = PriceIndex("moscow", pd.DataFrame(rows))
        self.assertEqual(self.lookup().count, 6)
        self.assertLess(self.lookup(floor=1).latest, self.lookup(floor=12).latest)

    def test_fallback_and_bound(self):
        self.assertEqual(LocalPrices().adjust(11_000_000, True, 2_000_000), 11_000_000)
        local = LocalPrices(4, 3, 10_000_000, 90_000_000)
        self.assertEqual(local.adjust(10_000_000, False, 2_000_000, refresh=False), 10_000_000)
        self.assertLess(local.adjust(10_000_000, True, 2_000_000), 12_200_000)
        self.assertLess(local.adjust(10_000_000, False, 2_000_000), 11_200_000)
