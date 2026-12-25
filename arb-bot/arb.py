#!/usr/bin/env python3
"""Arbitrage finder and stake calculator for Dabble vs Sportsbet. Never places bets.

  arb.py calc 2.10 2.05 --total 200     work out stakes for odds you typed in
  arb.py calc 2.10 2.05 --first 50      first bet is fixed at $50, match the rest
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

API = "https://api.the-odds-api.com/v4/sports"
BOOKS = {"dabble_au": "Dabble", "sportsbet": "Sportsbet"}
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
    """Yield {book: {outcome: price}} for each identical market both books offer."""
    found = {}
    for book in event.get("bookmakers", []):
        if book["key"] not in BOOKS:
            continue
        for m in book["markets"]:
            updated = m.get("last_update") or book.get("last_update")
            if not updated or (now - when(updated)).total_seconds() > max_age * 60:
                continue
            for o in m["outcomes"]:
                point = o.get("point")
                line = point
                if m["key"] == "spreads":  # home -3.5 and away +3.5 share a line
                    line = point if o["name"] == event["home_team"] else -point
                label = o["name"] if point is None else (
                    f"{o['name']} {point:+g}" if m["key"] == "spreads" else f"{o['name']} {point:g}")
                found.setdefault((m["key"], line), {}).setdefault(book["key"], {})[label] = o["price"]
    for (kind, _), by_book in found.items():
        # Different outcome sets mean different rules (e.g. draw offered at one book only).
        if len(by_book) == 2:
            a, b = by_book.values()
            if set(a) == set(b) and len(a) >= 2:
                yield kind, by_book


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def find(events, total, step=1.0, min_profit=0.01, max_age=10, now=None):
    now = now or datetime.now(timezone.utc)
    hits, compared, seen = [], 0, set()
    for e in events:
        if e["id"] in seen or when(e["commence_time"]) <= now:
            continue  # duplicates and matches already under way
        seen.add(e["id"])
        for kind, by_book in markets(e, now, max_age):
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
                hits.append({"event": e, "kind": kind, "legs": legs, "plan": p})
    return sorted(hits, key=lambda h: -h["plan"]["worst"]), compared


def fetch(sport, key):
    q = urllib.parse.urlencode({"apiKey": key, "bookmakers": ",".join(BOOKS),
                                "markets": "h2h,spreads,totals", "oddsFormat": "decimal"})
    try:
        with urllib.request.urlopen(f"{API}/{sport}/odds/?{q}", timeout=20) as r:
            return json.load(r), r.headers.get("x-requests-remaining")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        raise RuntimeError(f"HTTP {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"cannot connect: {getattr(e, 'reason', e)}") from None


def show(p, legs):
    for (book, label, odds), stake, profit in zip(legs, p["stakes"], p["profits"]):
        print(f"  {book:<10} ${stake:>8.2f} on {label} @ {odds:.2f}   if it wins: {profit:+.2f}")
    print(f"  Total in ${p['spent']:.2f}, worst result {p['worst']:+.2f} "
          f"(arb margin {p['margin']:+.2f}%)")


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
    s.add_argument("--sports", default=SPORTS)
    s.add_argument("--min-profit", type=float, default=0.01)
    s.add_argument("--max-age", type=float, default=10, help="ignore odds older than this many minutes")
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
        sys.exit("Set ODDS_API_KEY first (the-odds-api.com; Dabble odds need a paid plan).")
    events, left, ok = [], None, 0
    for sport in filter(None, a.sports.split(",")):
        try:
            got, left = fetch(sport, key)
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
        print(f"\n{e['home_team']} v {e['away_team']} | {h['kind']} | starts {when(e['commence_time']).astimezone():%a %d %b %H:%M %Z}")
        show(h["plan"], h["legs"])
    if hits:
        print("\nCheck both live prices, the line and the rules in the apps before placing either bet.")


if __name__ == "__main__":
    main()
