"""Player bets from Arbifold, which covers bet365 and the other Australian apps.

The key is not read here: it is saved in the environment and added to requests to api.arbifold.com.
Overs and unders come as separate markets, the unders with an "_ou" ending.
"""
import gzip
import json
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.arbifold.com/v1"
SPORTS = {
    "nfl": {"player_receiving_yards": "Receiving Yards", "player_rushing_yards": "Rushing Yards",
            "player_receptions": "Receptions", "player_passing_yards": "Passing Yards",
            "player_sacks": "Sacks"},
    "nba": {"player_points": "Points", "player_rebounds": "Rebounds", "player_assists": "Assists",
            "player_made_threes": "Threes Made", "player_points_rebounds_assists": "Pts + Reb + Ast"},
}
ODD = 1.2  # a price this many times the other apps' usual one is probably old or for another line
COST = 10  # credits one sport usually takes


def get(path, **params):
    url = f"{API}/{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip", "User-Agent": "arb-bot"})
    time.sleep(1.1)  # the free plan allows one request a second
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            body = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return json.loads(body)["data"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Arbifold HTTP {e.code}: {e.read()[:200].decode(errors='replace')}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"Arbifold: cannot connect: {getattr(e, 'reason', e)}") from None


def credits_left():
    return get("usage")["credits_remaining"]


def apps():
    """Australian bookmakers only: the feed also has overseas ones."""
    return {b["key"]: b["title"] for b in get("bookmakers") if b["region"] == "au"}


def fetch(sport):
    markets = ",".join(k + end for k in SPORTS[sport] for end in ("", "_ou"))
    return get(f"sports/{sport}/odds", markets=markets)


def find(events, stats, titles, total, step, max_age, now, plan, when):
    """Best over in one app against best under in another; returns (hits, bets compared, odd prices left out)."""
    hits, compared, odd = [], 0, 0
    for e in events:
        if when(e["commence_time"]) <= now:
            continue
        event = {"id": e["id"], "home_team": e["home"], "away_team": e["away"],
                 "commence_time": e["commence_time"]}
        offers = {}
        for m in e["markets"]:
            kind = m["key"].removesuffix("_ou")
            for o in m["outcomes"]:
                if kind not in stats or o["name"] not in ("Over", "Under") or not o.get("player"):
                    continue
                for p in o["prices"]:
                    others = [x["price"] for x in o["prices"] if x["bookmaker"] != p["bookmaker"]]
                    if p["bookmaker"] in titles and len(others) > 2 and p["price"] > ODD * statistics.median(others):
                        odd += p["price"] < 4  # long shots differ a lot anyway, so do not report them
                        continue
                    age = (now - when(p["read_at"])).total_seconds() / 60
                    if p["bookmaker"] in titles and age <= max_age:
                        offers.setdefault((kind, o["player"], o["line"]), {}).setdefault(
                            o["name"], []).append((p["price"], titles[p["bookmaker"]], age))
        for (kind, who, line), sides in offers.items():
            pairs = [(1 / a[0] + 1 / b[0], a, b) for a in sides.get("Over", [])
                     for b in sides.get("Under", []) if a[1] != b[1]]
            if not pairs:
                continue
            compared += 1
            _, a, b = min(pairs)
            legs = [(x[1], f"{who} {side} {line:g} {stats[kind]}", x[0])
                    for x, side in ((a, "Over"), (b, "Under"))]
            try:
                p = plan([leg[2] for leg in legs], total=total, step=step)
            except ValueError:
                continue
            if p["worst"] > 0:
                hits.append({"event": event, "kind": f"Player {stats[kind]}", "legs": legs, "plan": p,
                             "age": max(a[2], b[2]), "rules": []})
    return sorted(hits, key=lambda h: -h["plan"]["worst"] / h["plan"]["spent"]), compared, odd
