import os
import tempfile
import unittest
from datetime import datetime, timezone

import arb
import arbifold
import arblog
import dabble
import props
from arb import checks_left, find, least, pick_sports, plan, when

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

    def test_my_apps(self):
        mine = [t for t in arb.BOOKS.values() if arb.wanted(t, arb.MY_APPS)]
        self.assertEqual(sorted(mine), ["Dabble", "Sportsbet", "bet365"])
        self.assertTrue(arb.wanted("TAB", "all"))

    def test_min_percent(self):
        hits = [{"plan": plan(o, total=200)} for o in ((1.95, 2.2), (2.63, 1.83), (2.1, 2.1))]
        self.assertEqual([h["plan"]["worst"] for h in arb.big_enough(hits, 5)], [15.66, 10])
        self.assertEqual(len(arb.big_enough(hits, 0)), 3)

    def test_no_arb_and_budget(self):
        self.assertLess(plan([1.9, 1.9], total=100)["worst"], 0)
        self.assertLessEqual(plan([3.3, 3.4, 3.1], total=100)["spent"], 100)

    def test_least_matches_brute_force(self):
        for odds in ((2.04, 2.0), (2.1, 2.0), (2.2, 2.0), (1.64, 2.75), (2.03, 2.0), (1.9, 1.9)):
            totals = [x + y for x in range(1, 200) for y in range(1, 201 - x)
                      if min(round(x * odds[0] - x - y, 2), round(y * odds[1] - x - y, 2)) > 1]
            got = least(odds, 200)
            self.assertEqual(got and got["spent"], min(totals, default=None))
            if got:
                self.assertGreater(min(got["profits"]), 1)

    def test_least_three_way_and_cents(self):
        self.assertGreater(min(least((3.3, 3.4, 3.6), 200)["profits"]), 1)
        cents = least((2.1, 2.0), 200, step=0.01)
        self.assertLess(cents["spent"], 64)
        self.assertGreater(min(cents["profits"]), 1)

    def props(self, feed, dab, updated="2025-12-31T23:59:00Z", single=True):
        e = {"id": "1", "home_team": "A", "away_team": "B", "commence_time": "2026-01-02T00:00:00Z",
             "bookmakers": [{"key": "sportsbet", "markets": [{"key": "player_sacks", "last_update": updated,
                 "outcomes": [dict(zip(("description", "name", "point", "price"), o)) for o in feed]}]}]}
        d = {"markets": [{"id": 1, "name": "Sacks O/U", "status": "open", "isDisplayed": True,
                          "isSingleAllowed": single}],
             "selections": [{"id": i, "name": n} for i, (n, _) in enumerate(dab)],
             "prices": [{"selectionId": i, "marketId": 1, "price": p} for i, (_, p) in enumerate(dab)]}
        return props.find(e, d, {"player_sacks": "Sacks"}, arb.BOOKS, 200, 1, 0.01, 10, NOW, plan, when)

    def test_props(self):
        hits, n = self.props([("Tim Settle", "Over", 0.5, 2.63)], [("Tim Settle Jr. Under 0.5 Sacks", 1.83),
                                                                  ("Tim Settle Jr. Over 0.5 Sacks", 2.0)])
        self.assertEqual((n, hits[0]["plan"]["stakes"]), (1, [82, 118]))
        self.assertEqual([l[0] for l in hits[0]["legs"]], ["Sportsbet", "Dabble"])

    def test_props_must_match(self):
        feed = [("Tim Settle", "Over", 0.5, 2.63)]
        for name in ("Tim Settle Under 1.5 Sacks", "Tom Settle Under 0.5 Sacks",
                     "Tim Settle Over 0.5 Sacks", "Tim Settle Under 0.5 1st Half Sacks"):
            self.assertEqual(self.props(feed, [(name, 1.83)]), ([], 0))
        self.assertEqual(self.props(feed, [("Tim Settle Under 0.5 Sacks", 1.83)],
                                    updated="2025-12-31T20:00:00Z"), ([], 0))

    def test_props_skip_pickem_only(self):
        self.assertEqual(self.props([("Tim Settle", "Over", 0.5, 2.63)],
                                    [("Tim Settle Under 0.5 Sacks", 1.83)], single=False), ([], 0))

    def test_watch_budget(self):
        self.assertEqual(checks_left(datetime(2026, 12, 31, 19, 51)), 1)
        self.assertEqual(checks_left(datetime(2026, 12, 31, 5, 51)), 15)
        self.assertEqual(checks_left(datetime(2026, 12, 27, 5, 51)), 11 + 4 * 15)  # from a Sunday
        self.assertEqual(checks_left(datetime(2026, 12, 31, 23, 0)), 1)

    def test_player_sports(self):
        pick = arb.player_sports
        self.assertEqual(pick(30000, 450, 9), ["nfl", "nba"])
        self.assertEqual([pick(420, 71, h) for h in (5, 6, 7)], [["nfl"], ["nba"], ["nfl"]])
        self.assertEqual([pick(400, 68, h) for h in (8, 9, 10, 12)], [["nba"], [], ["nfl"], ["nba"]])
        self.assertEqual([bool(pick(500, 450, h)) for h in (5, 6, 7)], [False, True, False])
        self.assertEqual(pick(5, 1, 6), [])

    def test_props_across_all_apps(self):
        def book(key, over, under):
            return {"key": key, "markets": [{"key": "player_points", "last_update": "2025-12-31T23:59:00Z",
                "outcomes": [{"description": "Al Bo", "name": n, "point": 9.5, "price": p}
                             for n, p in (("Over", over), ("Under", under))]}]}
        e = {"id": "1", "bookmakers": [book("tab", 2.2, 1.7), book("neds", 1.7, 2.1), book("unibet", 2.0, 2.0)]}
        empty = {"markets": [], "selections": [], "prices": []}
        hits, n = props.find(e, empty, {"player_points": "Points"}, arb.BOOKS, 200, 1, 0.01, 10, NOW, plan, when)
        self.assertEqual((n, [l[0] for l in hits[0]["legs"]]), (1, ["TAB", "Neds"]))
        e["bookmakers"] = [book("tab", 2.2, 2.2)]  # both sides in one app is not a cross-app arb
        self.assertEqual(props.find(e, empty, {"player_points": "Points"}, arb.BOOKS, 200, 1, 0.01, 10,
                                    NOW, plan, when), ([], 0))

    def test_watch_props_moves_on(self):
        old = arb.prop_games, arb.credits_left, arb.check_props
        tried, now = [], datetime(2026, 12, 26, 13, 51)
        try:
            arb.prop_games = lambda key, hours: [(0, "basketball_nba", g, g) for g in "abc"]
            arb.credits_left = lambda key: 100

            def check(key, game, kinds, a):
                tried.append((game[2], len(kinds)))
                return (0, 100) if game[2] == "a" else (5, 98)
            arb.check_props = check
            self.assertTrue(arb.watch_props("k", None, now, 2))
            self.assertEqual(tried, [("a", 2), ("b", 2)])
            arb.check_props = lambda *x: (0, 100)
            self.assertFalse(arb.watch_props("k", None, now, 2))
        finally:
            arb.prop_games, arb.credits_left, arb.check_props = old

    def test_arbifold(self):
        def out(side, *prices, read="2025-12-31T23:55:00Z"):
            return {"name": side, "player": "Al Bo", "line": 0.5, "prices": [
                {"bookmaker": b, "price": p, "read_at": read} for b, p in prices]}
        def run(over, under):
            e = {"id": "1", "home": "A", "away": "B", "commence_time": "2026-01-02T00:00:00Z", "markets": [
                {"key": "player_sacks", "outcomes": [over]}, {"key": "player_sacks_ou", "outcomes": [under]}]}
            return arbifold.find([e], {"player_sacks": "Sacks"}, {"sportsbet": "Sportsbet", "bet365": "bet365"},
                                 200, 1, 15, NOW, plan, when)
        hits, n, _ = run(out("Over", ("sportsbet", 2.63), ("stake", 9)), out("Under", ("bet365", 1.83), ("stake", 9)))
        self.assertEqual((n, hits[0]["plan"]["stakes"]), (1, [82, 118]))  # overseas apps left out
        self.assertEqual([l[0] for l in hits[0]["legs"]], ["Sportsbet", "bet365"])
        self.assertEqual(run(out("Over", ("bet365", 2.63)), out("Under", ("bet365", 1.83))), ([], 0, 0))
        old = out("Under", ("bet365", 1.83), read="2025-12-31T22:00:00Z")
        self.assertEqual(run(out("Over", ("sportsbet", 2.63)), old), ([], 0, 0))
        under = out("Under", ("sportsbet", 2.25), ("a", 1.62), ("b", 1.63), ("c", 1.58))  # really Under 3.5
        self.assertEqual(run(out("Over", ("bet365", 2.4)), under), ([], 0, 1))

    def test_watch_takes_turns(self):
        seen = {x for h in range(8, 20) for x in pick_sports(list("abcde"), 1, h)}
        self.assertEqual(seen, set("abcde"))
        self.assertEqual(pick_sports(["a", "b"], 4, 9), ["a", "b"])
        self.assertEqual((pick_sports([], 4, 9), pick_sports(["a"], 0, 9)), ([], []))

    def test_bad_input(self):
        for odds, kw in (([2], {"total": 9}), ([1, 2], {"total": 9}), ([2, 2], {"total": 0})):
            with self.assertRaises(ValueError):
                plan(odds, **kw)

    def test_scan(self):
        hits, n = find([event("h2h", [("A", 2.2), ("B", 1.7)], [("A", 1.7), ("B", 2.2)])], 100, now=NOW)
        self.assertEqual((n, hits[0]["plan"]["worst"]), (1, 10))
        self.assertEqual([l[0] for l in hits[0]["legs"]], ["Dabble", "Sportsbet"])

    def test_unknown_books_ignored(self):
        e = event("h2h", [("A", 1.9), ("B", 1.8)], [("A", 2.2), ("B", 1.7)])
        e["bookmakers"].append({"key": "betfair_ex_au", "markets": [{"key": "h2h",
            "last_update": "2025-12-31T23:59:00Z",
            "outcomes": [{"name": "A", "price": 1.7}, {"name": "B", "price": 2.2}]}]})
        self.assertEqual(find([e], 100, now=NOW), ([], 1))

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

    def fixture(self, markets, name="Sydney Kings @ Perth Wildcats"):
        f = {"name": name, "status": "Open", "advertisedStart": "2026-01-02T00:05:00.000Z",
             "markets": [], "selections": [], "prices": []}
        for i, (title, prices) in enumerate(markets):
            f["markets"].append({"id": i, "name": title, "status": "open", "isDisplayed": True})
            for sel, price in prices:
                f["selections"].append({"id": (i, sel), "name": sel})
                f["prices"].append({"selectionId": (i, sel), "marketId": i, "price": price})
        return f

    def feed(self, kind, outs):
        e = event(kind, [], outs)
        e.update(home_team="Perth Wildcats", away_team="Sydney Kings")
        e["bookmakers"].pop(0)
        return e

    def test_dabble_merge(self):
        e = self.feed("spreads", [("Perth Wildcats", 1.7, -3.5), ("Sydney Kings", 2.2, 3.5)])
        f = self.fixture([("Handicap -3.5", [("Perth Wildcats -3.5", 2.2), ("Sydney Kings +3.5", 1.7)])])
        self.assertEqual(dabble.merge([e], [f], NOW), 1)
        hits, _ = find([e], 100, now=NOW)
        self.assertEqual([l[0] for l in hits[0]["legs"]], ["Dabble", "Sportsbet"])
        self.assertEqual(hits[0]["rules"], ["Handicap -3.5"])

    def test_dabble_copies_never_mixed(self):
        f = self.fixture([("Match Winner", [("Perth Wildcats", 2.5), ("Sydney Kings", 1.5)]),
                          ("Match Winner (Inc OT)", [("Perth Wildcats", 1.5), ("Sydney Kings", 2.5)])])
        e = self.feed("h2h", [("Perth Wildcats", 1.5), ("Sydney Kings", 1.5)])
        dabble.merge([e], [f], NOW)
        self.assertEqual(find([e], 100, now=NOW), ([], 2))

    def test_dabble_wrong_game(self):
        e = self.feed("h2h", [("Perth Wildcats", 1.5), ("Sydney Kings", 2.5)])
        f = self.fixture([], name="Sydney Kings @ Cairns Taipans")
        self.assertEqual(dabble.merge([e], [f], NOW), 0)

    def test_dabble_short_team_name(self):
        self.assertTrue(dabble.same("South East Melbourne Phoenix", "S.E. Melbourne Phoenix"))

    def test_dabble_similar_team_names(self):
        for home, away in (("S.E. Melbourne Phoenix", "Melbourne United"),
                           ("Manchester City", "Manchester United")):
            e = {"home_team": home, "away_team": away}
            self.assertEqual((dabble.side(home, e), dabble.side(away, e)), (home, away))
            self.assertIsNone(dabble.side("Perth Wildcats", e))
        self.assertIsNone(dabble.side("Manchester", e))

    def test_log(self):
        hits, _ = find([event("h2h", [("A", 2.2), ("B", 1.7)], [("A", 1.7), ("B", 2.2)])], 100, now=NOW)
        moved, _ = find([event("h2h", [("A", 2.3), ("B", 1.7)], [("A", 1.7), ("B", 2.2)])], 100, now=NOW)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "log.csv")
            self.assertIn("found in 2026-01: 0", arblog.summary("2026-01", path))
            self.assertEqual(arblog.add(hits, NOW, timezone.utc, path), 1)
            self.assertEqual(arblog.add(moved, NOW, timezone.utc, path), 0)  # same bets, new price
            self.assertIn("Not checked: 1, $10.00", arblog.summary("2026-01", path))
            arblog.mark(1, "yes", path)
            self.assertIn("Checked, real: 1, $10.00", arblog.summary("2026-01", path))
            self.assertIn("found in 2026-02: 0", arblog.summary("2026-02", path))
            with self.assertRaises(ValueError):
                arblog.mark(9, "yes", path)


unittest.main()
