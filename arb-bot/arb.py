#!/usr/bin/env python3
"""Arbitrage finder and stake calculator for Australian betting apps. Never places bets.

  arb.py calc 2.10 2.05 --total 200     work out stakes for odds you typed in
  arb.py calc 2.10 2.05 --first 50      first bet is fixed at $50, match the rest
  arb.py scan --total 200               compare live odds (needs ODDS_API_KEY)
  arb.py scan --free --total 200        low credit: head to head only
  arb.py watch --total 200              hourly check: match winner only, spreads credits over the month
  arb.py players --total 200            player bets in every NBA and NFL game, bet365 included (Arbifold)
  arb.py props --match Vikings          player bets for one game; 1 credit per bet type
  arb.py log                            this month's arbs and total profit
  arb.py log --real 3                   mark arb 3 as real after checking both apps (or --fake 3)

Checks NBA and NFL. Dabble prices come from Dabble itself, the other apps' prices from The Odds API.
bet365 is compared whenever the API returns it.
"""
import argparse
import itertools
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import arbifold
import arblog
import dabble
import props

API = "https://api.the-odds-api.com/v4/sports"
BOOKS = {"dabble_au": "Dabble", "sportsbet": "Sportsbet", "bet365_au": "bet365", "tab": "TAB",
         "ladbrokes_au": "Ladbrokes", "neds": "Neds", "pointsbetau": "PointsBet", "unibet": "Unibet",
         "betright": "Bet Right", "tabtouch": "TABtouch", "betr_au": "Betr",
         "picklebet_au": "Picklebet", "playup": "PlayUp", "boombet": "BoomBet", "swiftbet": "SwiftBet"}
MY_APPS = "Sportsbet,Dabble,bet365"
SPORTS = "basketball_nba,americanfootball_nfl"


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


def least(odds, cap, goal=1.0, step=1.0):
    """Smallest stakes that profit by more than `goal` whichever side wins, or None within `cap`."""
    for n in range(len(odds), int(cap / step + 1e-9) + 1):
        total = n * step
        stakes = []
        for o in odds:
            k = max(1, int((total + goal) / o / step))
            while k * step * o - total < goal + 0.01 - 1e-9:  # a full cent over the goal
                k += 1
            stakes.append(k)
        if sum(stakes) <= n:
            stakes = [round(k * step, 2) for k in stakes]
            spent = round(sum(stakes), 2)
            return {"stakes": stakes, "spent": spent,
                    "profits": [round(x * o - spent, 2) for x, o in zip(stakes, odds)]}
    return None


def markets(event, now, max_age):
    """Yield {book: {outcome: price}} for each identical market two or more books offer."""
    found, ages = {}, {}
    for book in event.get("bookmakers", []):
        if app(book["key"]) not in BOOKS:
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
            if len(outcomes) < 2:
                continue
            # Dabble may list one market twice under different rules: never mix the copies.
            copies = [b for b in group if "#" in b]
            others = {b: p for b, p in group.items() if "#" not in b}
            for own in [{c: group[c]} for c in copies] or [{}]:
                if len(own) + len(others) >= 2:
                    yield kind, {**own, **others}, ages[kind, line]


def app(key):
    return key.split("#")[0]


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
            legs, rules = [], []
            for label in next(iter(by_book.values())):
                book = max(by_book, key=lambda k: by_book[k][label])
                legs.append((BOOKS[app(book)], label, by_book[book][label]))
                rules += [b["rule"] for b in e["bookmakers"] if b["key"] == book and b.get("rule")]
            if len({leg[0] for leg in legs}) < 2:
                continue
            try:
                p = plan([leg[2] for leg in legs], total=total, step=step)
            except ValueError:
                continue
            if p["worst"] >= min_profit:
                hits.append({"event": e, "kind": kind, "legs": legs, "plan": p, "age": age,
                             "rules": list(dict.fromkeys(rules))})
    return sorted(hits, key=lambda h: -h["plan"]["worst"]), compared


def fetch(sport, key, kinds="h2h,spreads,totals"):
    q = urllib.parse.urlencode({"apiKey": key, "regions": "au",
                                "markets": kinds, "oddsFormat": "decimal"})
    try:
        with urllib.request.urlopen(f"{API}/{sport}/odds/?{q}", timeout=20) as r:
            return json.load(r), r.headers.get("x-requests-remaining")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        raise RuntimeError(f"HTTP {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"cannot connect: {getattr(e, 'reason', e)}") from None


def credits_left(key):
    """Credits remaining, from a feed call that is free."""
    try:
        with urllib.request.urlopen(f"{API}/?{urllib.parse.urlencode({'apiKey': key})}", timeout=20) as r:
            return int(float(r.headers["x-requests-remaining"]))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"cannot connect: {getattr(e, 'reason', e)}") from None


def checks_left(now):
    """Hourly checks left this month, this one included: 15 a day, 11 on Sundays."""
    count, day = 0, now.replace(hour=0, minute=0, second=0, microsecond=0)
    while day.month == now.month:
        for hour in range(5, 16 if day.weekday() == 6 else 20):
            count += day.replace(hour=hour, minute=51) >= now - timedelta(minutes=30)
        day += timedelta(days=1)
    return max(count, 1)


def pick_sports(playing, budget, hour):
    """Take turns between sports when there are more playing than credits for this check."""
    if not playing or budget < 1:
        return []
    start = hour * budget % len(playing) if len(playing) > budget else 0
    return (playing[start:] + playing[:start])[:budget]


def sports_to_watch(key, tz, hours=24):
    now = datetime.now(timezone.utc)
    playing = []
    for sport in SPORTS.split(","):
        try:
            fixtures = dabble.fetch(sport)
        except RuntimeError as e:
            print(f"! {sport}: {e}", file=sys.stderr)
            continue
        if any(f["status"] == "Open" and now < when(f["advertisedStart"]) <= now + timedelta(hours=hours)
               and any(dabble.kind_of(m["name"]) == "h2h" for m in f["markets"]) for f in fixtures):
            playing.append(sport)
    left, local = credits_left(key), now.astimezone(tz)
    budget = min(left, max(1, left // checks_left(local)))
    chosen = pick_sports(playing, budget, local.hour)
    print(f"Playing in the next {hours} hours: {', '.join(playing) or 'none'}")
    print(f"Credits left: {left}. Checking now: {', '.join(chosen) or 'none'}")
    return chosen


KINDS = {"h2h": "Head to Head", "spreads": "Line / Handicap", "totals": "Total Points"}


def show(p, legs):
    for i, ((book, label, odds), stake) in enumerate(zip(legs, p["stakes"]), 1):
        price = f"{odds:.3f}".rstrip("0")
        price += "0" * max(0, 2 - len(price.split(".")[1]))
        print(f"\nBET {i}: {book}\n  {label}\n  @ {price}\n  Bet ${stake:.2f}")
        result = p["profits"][i - 1]
        print(f"  If this wins: get back ${stake * odds:.2f}, {'profit' if result >= 0 else 'LOSS'} ${abs(result):.2f}")
    word = "Profit" if p["worst"] > 0 else "Worst result"
    print(f"\nTotal to bet: ${p['spent']:.2f}")
    print(f"{word}: ${p['worst']:.2f} minimum ({' / '.join(f'${x:.2f}' for x in p['stakes'])} on ${p['spent']:.2f})")
    print(f"Return on money in: {p['worst'] / p['spent'] * 100:+.2f}%")


def show_least(legs, cap, goal, step):
    print(f"\nLEAST MONEY to make over ${goal:.2f} whichever side wins:")
    small = least([leg[2] for leg in legs], cap, goal, step)
    if not small:
        print(f"  Not possible within ${cap:.2f} at these odds")
        return
    for (book, label, odds), stake, profit in zip(legs, small["stakes"], small["profits"]):
        print(f"  {book}, {label}: bet ${stake:.2f}, profit ${profit:.2f} if it wins")
    print(f"  Total to bet: ${small['spent']:.2f}")


def big_enough(hits, percent):
    """Keep arbs whose smallest profit is at least `percent` of the money put in."""
    kept = [h for h in hits if h["plan"]["worst"] / h["plan"]["spent"] * 100 >= percent - 1e-9]
    if len(kept) < len(hits):
        best = max(h["plan"]["worst"] / h["plan"]["spent"] * 100 for h in hits if h not in kept)
        print(f"Skipped {len(hits) - len(kept)} arb(s) under {percent:g}% (best {best:.2f}%).")
    return kept


def report(hits, a):
    hits = big_enough(hits, a.min_percent)
    for h in hits:
        e = h["event"]
        print(f"\n{'=' * 40}\n{' x '.join(dict.fromkeys(leg[0] for leg in h['legs']))} | {KINDS.get(h['kind'], h['kind'])}")
        print(f"MATCH: {e['home_team']} vs {e['away_team']}")
        print(f"Starts {when(e['commence_time']).astimezone(ZoneInfo(a.tz)):%A, %d %b %Y at %I:%M %p %Z}")
        show(h["plan"], h["legs"])
        show_least(h["legs"], a.total, a.goal, a.step)
        for rule in h["rules"]:
            print(f"Dabble market: {rule}")
        if h["kind"].startswith("Player"):
            print("Check both apps' rules for overtime and for a player who does not play.")
        else:
            print("Overtime and tie rules must be the same in both apps, or both bets can lose.")
        print(f"Status: odds up to {h['age']:.0f} min old, check both apps before betting")
    if hits and not a.no_log:
        added = arblog.add(hits, datetime.now(timezone.utc), ZoneInfo(a.tz))
        print(f"\nSaved {added} new arb(s) to the log. See them with: arb.py log")
    if hits:
        print("\nCheck both live prices, the line and the rules in the apps before placing either bet.")


def get(path, key, **params):
    q = urllib.parse.urlencode({"apiKey": key, **params})
    try:
        with urllib.request.urlopen(f"{API}/{path}?{q}", timeout=20) as r:
            return json.load(r), r.headers.get("x-requests-remaining")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"cannot connect: {getattr(e, 'reason', e)}") from None


def prop_games(key, hours=None, text=""):
    """Upcoming games both sources have, soonest first. Costs no credits."""
    now, games = datetime.now(timezone.utc), []
    for sport in props.STATS:
        try:
            fixtures, (events, _) = dabble.fetch(sport), get(f"{sport}/events", key)
        except RuntimeError as e:
            print(f"! {sport}: {e}", file=sys.stderr)
            continue
        for e in events:
            start = when(e["commence_time"])
            if start <= now or (hours and start > now + timedelta(hours=hours)):
                continue
            if text.lower() not in f"{e['home_team']} {e['away_team']}".lower():
                continue
            f = dabble.match(e, fixtures)
            if f:
                games.append((start, sport, e, f["id"]))
    return sorted(games, key=lambda g: g[0])


def check_props(key, game, kinds, a):
    _, sport, event, fixture = game
    print(f"Player bets: {event['away_team']} at {event['home_team']} ({', '.join(kinds)})")
    print(f"This check uses up to {len(kinds)} credits.")
    data, left = get(f"{sport}/events/{event['id']}/odds", key, regions="au",
                     markets=",".join(kinds), oddsFormat="decimal")
    stats = {k: props.STATS[sport][k] for k in kinds}
    hits, compared = props.find(data, props.fetch(fixture), stats, BOOKS, a.total, a.step, 0.01, 10,
                                datetime.now(timezone.utc), plan, when)
    print(f"Compared {compared} matching player bets. {len(hits)} arb(s). API credits left: {left}")
    report(hits, a)
    return compared, int(float(left))


def wanted(title, apps):
    return apps == "all" or title.lower() in [x.strip().lower() for x in apps.split(",")]


def check_players(sports, a):
    """Player bets in every game of a sport, across all Australian apps including bet365."""
    titles, hits = {k: t for k, t in arbifold.apps().items() if wanted(t, a.apps)}, []
    print("Apps: " + ", ".join(titles.values()))
    for sport in sports:
        events = arbifold.fetch(sport)
        found, compared, odd = arbifold.find(events, arbifold.SPORTS[sport], titles, a.total, a.step, 15,
                                        datetime.now(timezone.utc), plan, when)
        print(f"{sport.upper()} player bets: compared {compared}, {len(found)} arb(s) of any size, "
              f"left out {odd} price(s) far above the other apps")
        hits += found
    print(f"Arbifold credits left: {arbifold.credits_left()}")
    report(hits, a)


def watch_players(a, now):
    """Use Arbifold when its credits stretch to this check. False when they do not."""
    sports = player_sports(arbifold.credits_left(), checks_left(now), now.hour)
    if sports:
        check_players(sports, a)
    return bool(sports)


def player_sports(left, checks, hour):
    """Sports to check now. Early mornings come first; later checks share what is left."""
    if left < arbifold.COST:
        return []
    each = left / checks
    if each >= arbifold.COST * 2:
        return ["nfl", "nba"]
    every = 1
    if each < arbifold.COST * 0.7 and not (hour < 8 and (each >= 3 or hour == 6)):
        every = math.ceil(arbifold.COST * 0.9 / each)
        if hour % every:
            return []
    return [("nba", "nfl")[hour // every % 2]]


def watch_budget(key, now):
    left = credits_left(key)
    return min(left, max(1, left // checks_left(now)))


def watch_props(key, a, now, budget):
    """Check player bets game by game until this check's credits are used. False when none are on."""
    games, turn, found = prop_games(key, hours=24), now.hour // 2, False
    left = credits_left(key)
    floor = left - budget
    for i in range(len(games)):
        if left <= floor:
            break
        game = games[(turn + i) % len(games)]
        kinds = pick_sports(props.usual(game[1]), left - floor, turn)
        # A game with no player bets posted yet costs nothing, so carry on to the next one.
        compared, left = check_props(key, game, kinds, a)
        found = found or compared > 0
    return found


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
    s.add_argument("--free", action="store_true", help="low-credit mode: head to head only")
    s.add_argument("--min-profit", type=float, default=0.01)
    s.add_argument("--max-age", type=float, default=10, help="ignore odds older than this many minutes")
    s.add_argument("--tz", default="Australia/Sydney", help="time zone for start times")
    s.add_argument("--no-log", action="store_true", help="do not save arbs to the log")
    w = sub.add_parser("watch")
    w.add_argument("--total", type=float, default=100)
    w.add_argument("--tz", default="Australia/Perth")
    pr = sub.add_parser("props")
    pr.add_argument("--match", required=True, help="part of a team name")
    pr.add_argument("--markets", help="for example player_sacks,player_rush_yds; default all for the sport")
    pr.add_argument("--total", type=float, default=100)
    pr.add_argument("--tz", default="Australia/Perth")
    pl = sub.add_parser("players")
    pl.add_argument("--sports", default="nfl,nba")
    pl.add_argument("--total", type=float, default=100)
    pl.add_argument("--tz", default="Australia/Perth")
    pl.add_argument("--no-log", action="store_true")
    lg = sub.add_parser("log")
    lg.add_argument("--month", help="YYYY-MM, default this month")
    lg.add_argument("--tz", default="Australia/Sydney")
    mk = lg.add_mutually_exclusive_group()
    mk.add_argument("--real", type=int, metavar="N", help="both apps matched the prices and rules")
    mk.add_argument("--fake", type=int, metavar="N", help="the prices or rules did not match")
    for x in (s, w, pr, pl):
        x.add_argument("--apps", default=MY_APPS, help='apps to compare, or "all"')
        x.add_argument("--min-percent", type=float, default=3, help="ignore arbs that return less than this")
    for x in (c, s, w, pr, pl):
        x.add_argument("--step", type=float, default=1, help="round stakes to this many dollars")
        x.add_argument("--goal", type=float, default=1, help="profit to beat when working out the least money needed")
    a = ap.parse_args()

    if a.cmd == "calc":
        try:
            p = plan(a.odds, a.total, a.first, a.step)
        except ValueError as e:
            sys.exit(f"Error: {e}")
        print("ARB: profit whichever side wins" if p["worst"] > 0 else "NO ARB: do not bet, at least one result does not profit")
        legs = [(f"Bet {i}", f"outcome {i}", o) for i, o in enumerate(a.odds, 1)]
        show(p, legs)
        if a.first is None:
            show_least(legs, a.total, a.goal, a.step)
        return

    if a.cmd == "log":
        number = a.fake if a.real is None else a.real
        if number is not None:
            try:
                arblog.mark(number, "no" if a.real is None else "yes")
            except ValueError as e:
                sys.exit(f"Error: {e}")
        print(arblog.summary(a.month or f"{datetime.now(ZoneInfo(a.tz)):%Y-%m}"))
        return

    for k in [k for k, title in BOOKS.items() if not wanted(title, a.apps)]:
        del BOOKS[k]
    if a.cmd == "players":
        try:
            check_players(a.sports.split(","), a)
        except (RuntimeError, KeyError) as e:
            sys.exit(f"Could not check: {e}")
        return

    key = os.environ.get("ODDS_API_KEY")
    if not key:
        sys.exit("Set ODDS_API_KEY first (the-odds-api.com; a free key works).")
    if a.cmd in ("watch", "props"):
        a.no_log = False
        try:
            if a.cmd == "props":
                games = prop_games(key, text=a.match)
                if not games:
                    sys.exit("No upcoming NFL or NBA game with that team name on Dabble and the odds feed.")
                kinds = [k for k in props.STATS[games[0][1]]
                         if (k in a.markets.split(",") if a.markets else k not in props.ONE_SIDED)]
                if not kinds:
                    sys.exit("Bet types for this sport: " + ", ".join(props.STATS[games[0][1]]))
                check_props(key, games[0], kinds, a)
                return
            now = datetime.now(ZoneInfo(a.tz))
            try:
                if watch_players(a, now) and now.hour % 2:
                    return  # match winners are checked on the even hours
            except RuntimeError as e:
                print(f"! {e}", file=sys.stderr)
            budget = watch_budget(key, now)
            plenty = budget >= 20  # enough to check match winners and player bets every hour
            if (plenty or now.hour % 2) and watch_props(key, a, now, budget - 2 * plenty) and not plenty:
                return
        except RuntimeError as e:
            sys.exit(f"Could not check: {e}")
    if a.cmd == "watch":
        a.free, a.markets, a.min_profit, a.max_age, a.no_log = False, "h2h", 0.01, 10, False
        try:
            a.sports = ",".join(sports_to_watch(key, ZoneInfo(a.tz)))
        except RuntimeError as e:
            sys.exit(f"Could not check: {e}")
        if not a.sports:
            print("Nothing to check this time.")
            return
    sports = [x for x in (a.sports or SPORTS).split(",") if x]
    kinds = a.markets or ("h2h" if a.free else "h2h,spreads,totals")
    print(f"This scan uses up to {len(sports) * len(kinds.split(','))} credits.")
    events, left, ok, seen = [], None, 0, set()
    for sport in sports:
        try:
            got, left = fetch(sport, key, kinds)
            events += got
            ok += 1
            for e in got:
                seen.update(b["key"] for b in e["bookmakers"])
            if dabble.merge(got, dabble.fetch(sport), datetime.now(timezone.utc)):
                seen.add("dabble_au")
        except RuntimeError as e:
            print(f"! {sport}: {e}", file=sys.stderr)
    if not ok:
        sys.exit("No odds could be loaded, so nothing was compared.")
    hits, compared = find(events, a.total, a.step, a.min_profit, a.max_age)
    print("Apps with odds: " + (", ".join(n for k, n in BOOKS.items() if k in seen) or "none"))
    missing = [n for k, n in BOOKS.items() if k not in seen]
    if missing:
        print("No odds returned for: " + ", ".join(missing))
    print(f"Compared {compared} matching markets. {len(hits)} arb(s). API credits left: {left}")
    report(hits, a)


if __name__ == "__main__":
    main()
