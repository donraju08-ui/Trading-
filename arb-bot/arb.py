#!/usr/bin/env python3
"""Arbitrage finder and stake calculator for Dabble, Sportsbet and bet365. Never places bets.

  arb.py calc 2.10 2.05 --total 200     work out stakes for odds you typed in
  arb.py calc 2.10 2.05 --first 50      first bet is fixed at $50, match the rest
  arb.py scan --free --total 200        free key: Sportsbet, TAB, Ladbrokes and others
  arb.py scan --total 200               compare live odds (needs ODDS_API_KEY)
"""
import argparse
import itertools
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

API = "https://api.the-odds-api.com/v4/sports"
BOOKS = {"dabble_au": "Dabble", "sportsbet": "Sportsbet", "bet365_au": "bet365"}
# Books not known to be paid-only on the feed, for use with a free key.
FREE_BOOKS = {"sportsbet": "Sportsbet", "tab": "TAB", "ladbrokes_au": "Ladbrokes",
              "betr_au": "Betr", "tabtouch": "TABtouch", "unibet": "Unibet"}
FREE_SPORTS = "basketball_nbl,cricket_big_bash,basketball_nba"
SPORTS = ("upcoming,aussierules_afl,rugbyleague_nrl,basketball_nba,basketball_nbl,"
          "cricket_big_bash,soccer_australia_aleague,soccer_epl,americanfootball_nfl")


def plan(odds, total=None, first=None, step=1.0):
    """Equal-payout stakes, rounded to `step`; profit is measured after rounding."""
    if len(odds) < 2 or any(o <= 1 for o in odds):
        raise ValueError("need at least two decimal odds, each above 1.00")
    if step <= 0 or (total if first is None else first) <= 0:
        raise ValueError("stakes and rounding step must be above zero")
    inverse = sum(1 / o for o in odds)
    payout = first * odds[0] if first is not None else total / inverse
    choices = []
    for i, o in enumerate(odds):
        if i == 0 and first is not None:
            choices.append([first])
        else:
            low = int(payout / o / step)
            choices.append([round(n * step, 2) for n in (low, low + 1) if n > 0])
    best = None
    for stakes in itertools.product(*choices):
        spent = sum(stakes)
        if first is None and spent > total + 1e-9:
            continue
        profits = [round(s * o - spent, 2) for s, o in zip(stakes, odds)]
        key = (min(profits), sum(profits))
        if best is None or key > best[0]:
            best = (key, stakes, spent, profits)
    if best is None:
        raise ValueError("total is too small for this rounding step")
    _, stakes, spent, profits = best
    return {"margin": (1 / inverse - 1) * 100, "stakes": list(stakes),
            "spent": round(spent, 2), "profits": profits, "worst": min(profits)}


def markets(event, now, max_age):
    """Yield {book: {outcome: price}} for each identical market two or more books offer."""
    found, ages = {}, {}
    for book in event.get("bookmakers", []):
        if book["key"] not in BOOKS:
            continue
        for m in book["markets"]:
            updated = m.get("last_update") or book.get("last_update")
            age = (now - when(updated)).total_seconds() / 60 if updated else None
            if age is None or age > max_age:
                continue
            for o in m["outcomes"]:
                point = o.get("point")
                line = point
                if m["key"] == "spreads":  # home -3.5 and away +3.5 share a line
                    line = point if o["name"] == event["home_team"] else -point
                label = o["name"] if point is None else (
                    f"{o['name']} {point:+g}" if m["key"] == "spreads" else f"{o['name']} {point:g}")
                found.setdefault((m["key"], line), {}).setdefault(book["key"], {})[label] = o["price"]
                ages[m["key"], line] = max(age, ages.get((m["key"], line), 0))
    for (kind, line), by_book in found.items():
        # Different outcome sets mean different rules (e.g. draw offered at one book only).
        groups = {}
        for book, prices in by_book.items():
            groups.setdefault(frozenset(prices), {})[book] = prices
        for outcomes, group in groups.items():
            if len(group) >= 2 and len(outcomes) >= 2:
                yield kind, group, ages[kind, line]


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def find(events, total, step=1.0, min_profit=0.01, max_age=10, now=None):
    now = now or datetime.now(timezone.utc)
    hits, compared, seen = [], 0, set()
    for e in events:
        if e["id"] in seen or when(e["commence_time"]) <= now:
            continue  # duplicates and matches already under way
        seen.add(e["id"])
        for kind, by_book, age in markets(e, now, max_age):
            compared += 1
            legs = []
            for label in next(iter(by_book.values())):
                book = max(by_book, key=lambda k: by_book[k][label])
                legs.append((BOOKS[book], label, by_book[book][label]))
            if len({leg[0] for leg in legs}) < 2:
                continue
            try:
                p = plan([leg[2] for leg in legs], total=total, step=step)
            except ValueError:
                continue
            if p["worst"] >= min_profit:
                hits.append({"event": e, "kind": kind, "legs": legs, "plan": p, "age": age})
    return sorted(hits, key=lambda h: -h["plan"]["worst"]), compared


def fetch(sport, key, kinds="h2h,spreads,totals"):
    q = urllib.parse.urlencode({"apiKey": key, "bookmakers": ",".join(BOOKS),
                                "markets": kinds, "oddsFormat": "decimal"})
    try:
        with urllib.request.urlopen(f"{API}/{sport}/odds/?{q}", timeout=20) as r:
            return json.load(r), r.headers.get("x-requests-remaining")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        raise RuntimeError(f"HTTP {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"cannot connect: {getattr(e, 'reason', e)}") from None


KINDS = {"h2h": "Head to Head", "spreads": "Line / Handicap", "totals": "Total Points"}


def show(p, legs):
    for i, ((book, label, odds), stake) in enumerate(zip(legs, p["stakes"]), 1):
        price = f"{odds:.3f}".rstrip("0")
        price += "0" * max(0, 2 - len(price.split(".")[1]))
        print(f"\nBET {i}: {book}\n  {label}\n  @ {price}\n  Bet ${stake:.2f}")
    word = "Profit" if p["worst"] > 0 else "Worst result"
    print(f"\n{word}: ${p['worst']:.2f} minimum ({' / '.join(f'${x:.2f}' for x in p['stakes'])} on ${p['spent']:.2f})")
    print(f"Return on money in: {p['worst'] / p['spent'] * 100:+.2f}%")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("calc")
    c.add_argument("odds", type=float, nargs="+")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--total", type=float, default=100)
    g.add_argument("--first", type=float, help="fixed stake already chosen for the first odds")
    s = sub.add_parser("scan")
    s.add_argument("--total", type=float, default=100)
    s.add_argument("--sports", help="comma-separated sport keys")
    s.add_argument("--markets", help="h2h,spreads,totals; each costs 1 credit per sport")
    s.add_argument("--free", action="store_true", help="free-key mode: other AU books, head to head only, 3 sports")
    s.add_argument("--min-profit", type=float, default=0.01)
    s.add_argument("--max-age", type=float, default=10, help="ignore odds older than this many minutes")
    s.add_argument("--tz", default="Australia/Sydney", help="time zone for start times")
    for x in (c, s):
        x.add_argument("--step", type=float, default=1, help="round stakes to this many dollars")
    a = ap.parse_args()

    if a.cmd == "calc":
        try:
            p = plan(a.odds, a.total, a.first, a.step)
        except ValueError as e:
            sys.exit(f"Error: {e}")
        print("ARB: profit whichever side wins" if p["worst"] > 0 else "NO ARB: do not bet, at least one result does not profit")
        show(p, [(f"Bet {i}", f"outcome {i}", o) for i, o in enumerate(a.odds, 1)])
        return

    key = os.environ.get("ODDS_API_KEY")
    if not key:
        sys.exit("Set ODDS_API_KEY first (the-odds-api.com; a free key works with --free; Dabble and bet365 need a paid plan).")
    if a.free:
        BOOKS.clear()
        BOOKS.update(FREE_BOOKS)
    sports = [x for x in (a.sports or (FREE_SPORTS if a.free else SPORTS)).split(",") if x]
    kinds = a.markets or ("h2h" if a.free else "h2h,spreads,totals")
    print(f"This scan uses up to {len(sports) * len(kinds.split(','))} credits.")
    events, left, ok = [], None, 0
    for sport in sports:
        try:
            got, left = fetch(sport, key, kinds)
            events += got
            ok += 1
        except RuntimeError as e:
            print(f"! {sport}: {e}", file=sys.stderr)
    if not ok:
        sys.exit("No odds could be loaded, so nothing was compared.")
    hits, compared = find(events, a.total, a.step, a.min_profit, a.max_age)
    print(f"Compared {compared} matching markets. {len(hits)} arb(s). API credits left: {left}")
    for h in hits:
        e = h["event"]
        print(f"\n{'=' * 40}\n{' x '.join(dict.fromkeys(leg[0] for leg in h['legs']))} | {KINDS[h['kind']]}")
        print(f"MATCH: {e['home_team']} vs {e['away_team']}")
        print(f"Starts {when(e['commence_time']).astimezone(ZoneInfo(a.tz)):%A, %d %b %Y at %I:%M %p %Z}")
        show(h["plan"], h["legs"])
        print(f"Status: odds up to {h['age']:.0f} min old, check both apps before betting")
    if hits:
        print("\nCheck both live prices, the line and the rules in the apps before placing either bet.")


if __name__ == "__main__":
    main()
