"""Compare player over/under bets, such as sacks or points, between Dabble and Sportsbet."""
import json
import re
import subprocess

DETAILS = "https://api.dabble.com.au/sportfixtures/details/{}"
# Odds-feed market -> the words Dabble puts after the line.
STATS = {
    "americanfootball_nfl": {"player_reception_yds": "Receiving Yards", "player_rush_yds": "Rushing Yards",
                             "player_receptions": "Receptions", "player_pass_yds": "Passing Yards",
                             "player_sacks": "Sacks"},
    "basketball_nba": {"player_points": "Points", "player_rebounds": "Rebounds",
                       "player_assists": "Assists", "player_threes": "Threes Made",
                       "player_points_rebounds_assists": "Pts + Reb + Ast"},
}
# Only one side is on offer (Dabble has sacks in Pick'Em only), so these cannot make an arb
# until an app such as bet365 supplies the "No" side. Checked only when asked for by name.
ONE_SIDED = {"player_sacks"}


def usual(sport):
    return [k for k in STATS[sport] if k not in ONE_SIDED]


def player(name):
    """Name without punctuation or Jr/Sr, which the two apps write differently."""
    words = re.sub(r"[^a-z ]", "", name.lower().replace("-", " ")).split()
    return " ".join(w for w in words if w not in ("jr", "sr", "ii", "iii", "iv"))


def fetch(fixture_id):
    r = subprocess.run(["curl", "-sS", "-f", "-m", "30", DETAILS.format(fixture_id)],
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"Dabble: {r.stderr.strip()}")
    data = json.loads(r.stdout)["data"]
    return data.get("sportFixtureDetail", data)


def dabble_prices(details, stats):
    """{(market, player, line, side): (price, Dabble's market name)} for full-game bets."""
    wanted = {label: key for key, label in stats.items()}
    names = {s["id"]: s["name"] for s in details["selections"]}
    open_markets = {m["id"]: m["name"] for m in details["markets"]
                    if m["status"] == "open" and m["isDisplayed"] and m.get("isSingleAllowed", True)}  # skip Pick'Em-only bets
    out = {}
    for p in details["prices"]:
        m = re.fullmatch(r"(.+) (Over|Under) (\d+(?:\.\d+)?) (.+)", names.get(p["selectionId"], ""))
        if p["marketId"] not in open_markets or not m or m[4] not in wanted:
            continue
        key = (wanted[m[4]], player(m[1]), float(m[3]), m[2])
        if key not in out or p["price"] > out[key][0]:
            out[key] = (p["price"], open_markets[p["marketId"]])
    return out


def find(event, details, stats, books, total, step, min_profit, max_age, now, plan, when):
    """Best over in one app against best under in another; returns (hits, bets compared)."""
    offers = {}  # (market, player, line) -> side -> {app: (price, age, name, Dabble's market name)}
    for (kind, who, line, side), (price, rule) in dabble_prices(details, stats).items():
        offers.setdefault((kind, who, line), {}).setdefault(side, {})["Dabble"] = (price, 0, who.title(), rule)
    for book in event.get("bookmakers", []):
        app = books.get(book["key"])
        if not app or app == "Dabble":
            continue
        for m in book["markets"]:
            age = (now - when(m["last_update"])).total_seconds() / 60
            if m["key"] not in stats or age > max_age:
                continue
            for o in m["outcomes"]:
                if o["name"] in ("Over", "Under") and o.get("point") is not None and o.get("description"):
                    key = (m["key"], player(o["description"]), float(o["point"]))
                    offers.setdefault(key, {}).setdefault(o["name"], {})[app] = (
                        o["price"], age, o["description"], None)
    hits, compared = [], 0
    for (kind, who, line), sides in offers.items():
        pairs = [(1 / over[0] + 1 / under[0], a, b) for a, over in sides.get("Over", {}).items()
                 for b, under in sides.get("Under", {}).items() if a != b]
        if not pairs:
            continue
        compared += 1
        _, a, b = min(pairs)
        over, under = sides["Over"][a], sides["Under"][b]
        name = over[2] if a != "Dabble" else under[2]
        legs = [(app, f"{name} {side} {line:g} {stats[kind]}", offer[0])
                for app, side, offer in ((a, "Over", over), (b, "Under", under))]
        try:
            p = plan([leg[2] for leg in legs], total=total, step=step)
        except ValueError:
            continue
        if p["worst"] >= min_profit:
            hits.append({"event": event, "kind": f"Player {stats[kind]}", "legs": legs, "plan": p,
                         "age": max(over[1], under[1]), "rules": [x[3] for x in (over, under) if x[3]]})
    return sorted(hits, key=lambda h: -h["plan"]["worst"]), compared
