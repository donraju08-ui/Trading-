"""Compare player over/under bets, such as sacks or points, between Dabble and Sportsbet."""
import json
import re
import subprocess

DETAILS = "https://api.dabble.com.au/sportfixtures/details/{}"
# Odds-feed market -> the words Dabble puts after the line.
# NFL sacks are left out: Dabble offers them in Pick'Em only, not as single bets.
STATS = {
    "americanfootball_nfl": {"player_reception_yds": "Receiving Yards", "player_rush_yds": "Rushing Yards",
                             "player_receptions": "Receptions", "player_pass_yds": "Passing Yards"},
    "basketball_nba": {"player_points": "Points", "player_rebounds": "Rebounds",
                       "player_assists": "Assists", "player_threes": "Threes Made",
                       "player_points_rebounds_assists": "Pts + Reb + Ast"},
    "basketball_nbl": {"player_points": "Points", "player_rebounds": "Rebounds",
                       "player_assists": "Assists", "player_threes": "Threes Made"},
}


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


def find(event, details, stats, total, step, min_profit, max_age, now, plan, when):
    """Arbs with one side in each app; returns (hits, number of pairs compared)."""
    mine, hits, compared = dabble_prices(details, stats), [], 0
    for book in event.get("bookmakers", []):
        if book["key"] != "sportsbet":
            continue
        for m in book["markets"]:
            age = (now - when(m["last_update"])).total_seconds() / 60
            if m["key"] not in stats or age > max_age:
                continue
            for o in m["outcomes"]:
                if o["name"] not in ("Over", "Under") or o.get("point") is None or not o.get("description"):
                    continue
                other = "Under" if o["name"] == "Over" else "Over"
                match = mine.get((m["key"], player(o["description"]), float(o["point"]), other))
                if not match:
                    continue
                compared += 1
                label = f"{o['description']} {{}} {o['point']:g} {stats[m['key']]}"
                legs = [("Sportsbet", label.format(o["name"]), o["price"]),
                        ("Dabble", label.format(other), match[0])]
                try:
                    p = plan([leg[2] for leg in legs], total=total, step=step)
                except ValueError:
                    continue
                if p["worst"] >= min_profit:
                    hits.append({"event": event, "kind": f"Player {stats[m['key']]}", "legs": legs,
                                 "plan": p, "age": age, "rules": [match[1]]})
    return sorted(hits, key=lambda h: -h["plan"]["worst"]), compared
