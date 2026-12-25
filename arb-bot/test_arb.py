import unittest
from datetime import datetime, timezone
from arb import find, plan

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def event(kind, dabble, sportsbet, start="2026-01-02T00:00:00Z", updated="2025-12-31T23:59:00Z"):
    def book(key, outs):
        return {"key": key, "markets": [{"key": kind, "last_update": updated, "outcomes": [
            dict(zip(("name", "price", "point"), o)) for o in outs]}]}
    return {"id": "1", "home_team": "A", "away_team": "B", "commence_time": start,
            "bookmakers": [book("dabble_au", dabble), book("sportsbet", sportsbet)]}


class T(unittest.TestCase):
    def test_known_arb(self):
        p = plan([2.1, 2.1], total=100)
        self.assertEqual((p["stakes"], p["worst"]), ([50, 50], 5))

    def test_fixed_first(self):
        p = plan([2.1, 2.05], first=50)
        self.assertEqual((p["stakes"], p["profits"]), ([50, 51], [4, 3.55]))

    def test_screenshot_example(self):
        p = plan([2.38, 1.909], total=200, step=0.01)
        self.assertEqual((p["stakes"], p["worst"]), ([89.02, 110.98], 11.86))

    def test_no_arb_and_budget(self):
        self.assertLess(plan([1.9, 1.9], total=100)["worst"], 0)
        self.assertLessEqual(plan([3.3, 3.4, 3.1], total=100)["spent"], 100)

    def test_bad_input(self):
        for odds, kw in (([2], {"total": 9}), ([1, 2], {"total": 9}), ([2, 2], {"total": 0})):
            with self.assertRaises(ValueError):
                plan(odds, **kw)

    def test_scan(self):
        hits, n = find([event("h2h", [("A", 2.2), ("B", 1.7)], [("A", 1.7), ("B", 2.2)])], 100, now=NOW)
        self.assertEqual((n, hits[0]["plan"]["worst"]), (1, 10))
        self.assertEqual([l[0] for l in hits[0]["legs"]], ["Dabble", "Sportsbet"])

    def test_three_books_picks_best_two(self):
        e = event("h2h", [("A", 1.9), ("B", 1.8)], [("A", 2.2), ("B", 1.7)])
        e["bookmakers"].append({"key": "bet365_au", "markets": [{"key": "h2h",
            "last_update": "2025-12-31T23:59:00Z",
            "outcomes": [{"name": "A", "price": 1.7}, {"name": "B", "price": 2.2}]}]})
        hits, _ = find([e], 100, now=NOW)
        self.assertEqual([l[0] for l in hits[0]["legs"]], ["Sportsbet", "bet365"])

    def test_spread_lines(self):
        same = event("spreads", [("A", 2.2, -3.5), ("B", 1.7, 3.5)], [("A", 1.7, -3.5), ("B", 2.2, 3.5)])
        diff = event("spreads", [("A", 2.2, -3.5), ("B", 1.7, 3.5)], [("A", 1.7, 3.5), ("B", 2.2, -3.5)])
        self.assertEqual(len(find([same], 100, now=NOW)[0]), 1)
        self.assertEqual(find([diff], 100, now=NOW), ([], 0))

    def test_rejects_unsafe(self):
        good = ([("A", 2.2), ("B", 1.7)], [("A", 1.7), ("B", 2.2)])
        bad = [event("h2h", *good, start="2025-12-31T00:00:00Z"),
               event("h2h", *good, updated="2025-12-31T20:00:00Z"),
               event("h2h", good[0], good[1] + [("Draw", 9)]),
               event("totals", [("Over", 2.2, 9.5), ("Under", 1.7, 9.5)], [("Over", 1.7, 10.5), ("Under", 2.2, 10.5)])]
        for e in bad:
            self.assertEqual(find([e], 100, now=NOW)[0], [])


unittest.main()
