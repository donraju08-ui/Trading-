"""Read Dabble's public prices and add them to odds-feed events as another bookmaker."""
import json
import re
import subprocess
from datetime import datetime

API = "https://api.dabble.com.au/competitions/{}/sport-fixtures"
COMPETITIONS = {
    "basketball_nba": "090c2877-4d13-4f6e-8faf-886092153c58",
    "basketball_nbl": "fe4baaa4-265a-49d7-b498-f77b1602c145",
    "basketball_ncaab": "c4b20c71-494b-48d2-9d69-78224cf09ce3",
    "basketball_euroleague": "503fab0f-6695-4a5b-b6aa-23af55d271bc",
    "americanfootball_nfl": "fa66826c-2e37-4460-b21e-e7ec6974256e",
    "americanfootball_ncaaf": "eb345fd7-9008-41fb-bf61-8720d3bb204f",
    "icehockey_nhl": "0d27f856-4427-4ec8-95f5-fdb6388f3b22",
    "cricket_big_bash": "f5a4f6a7-b399-4a54-82c8-e5ee507998c6",
    "cricket_international_t20": "488ec07d-9ef1-4d87-bc83-02ce2b77c8cd",
    "soccer_epl": "0d7a76d7-fdf1-408d-b341-62c08b005a8d",
    "soccer_australia_aleague": "63aa7614-af35-4e03-8ed2-f5fde27eb3ee",
    "soccer_efl_champ": "3344966e-88c8-46ba-b05a-d213871ee11f",
}
FILLER = {"fc", "bc", "afc", "the", "win", "state", "city", "united"}


def fetch(sport):
    """Fixtures for a sport, or [] if Dabble has no known competition for it."""
    if sport not in COMPETITIONS:
        return []
    r = subprocess.run(["curl", "-sS", "-f", "-m", "30", API.format(COMPETITIONS[sport])],
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"Dabble: {r.stderr.strip()}")
    return json.loads(r.stdout)["data"]


def words(name):
    return set(re.sub(r"[^a-z0-9 ]", " ", name.lower().replace("s.e.", "south east")).split())


def same(a, b):
    x, y = words(a) - FILLER, words(b) - FILLER
    return bool(x and y) and len(x & y) / min(len(x), len(y)) >= 0.6


def side(name, event):
    """The feed's team name for a Dabble selection, or None when it is not clear."""
    def score(team):
        return len(words(name) & words(team)) / len(words(name) | words(team)) if same(name, team) else 0
    home, away = event["home_team"], event["away_team"]
    if score(home) == score(away):
        return None
    return home if score(home) > score(away) else away


def kind_of(name):
    n = name.lower()
    if n.startswith("handicap"):
        return "spreads"
    if n.startswith(("total points", "total goals")):
        return "totals"
    if n.startswith("match") and ("winner" in n or "result" in n):
        return "h2h"
    return None


def outcome(kind, name, price, event):
    if kind == "h2h":
        team = "Draw" if name == "Draw" else side(name, event)
        return team and {"name": team, "price": price}
    m = re.fullmatch(r"(.+?) ([+-]?\d+(?:\.\d+)?)(?: Points| Goals)?", name)
    if not m:
        return None
    label = m[1] if kind == "totals" else side(m[1], event)
    if not label or (kind == "totals" and label not in ("Over", "Under")):
        return None
    return {"name": label, "point": float(m[2]), "price": price}


def match(event, fixtures):
    """The open Dabble fixture for a feed event, or None."""
    start = datetime.fromisoformat(event["commence_time"].replace("Z", "+00:00"))
    for f in fixtures:
        teams = re.split(r" @ | v ", f["name"])
        if (f["status"] == "Open" and len(teams) == 2
                and {side(t, event) for t in teams} == {event["home_team"], event["away_team"]}
                and abs((datetime.fromisoformat(f["advertisedStart"].replace("Z", "+00:00"))
                         - start).total_seconds()) < 7200):
            return f
    return None


def merge(events, fixtures, now):
    """Add Dabble to each feed event it matches; returns how many matched."""
    matched = 0
    for f in fixtures:
        teams = re.split(r" @ | v ", f["name"])
        if f["status"] != "Open" or len(teams) != 2:
            continue
        start = datetime.fromisoformat(f["advertisedStart"].replace("Z", "+00:00"))
        found = [e for e in events if {side(t, e) for t in teams} == {e["home_team"], e["away_team"]}
                 and abs((datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
                          - start).total_seconds()) < 7200]
        if len(found) != 1:
            continue
        event, matched = found[0], matched + 1
        names = {s["id"]: s["name"] for s in f["selections"]}
        for i, m in enumerate(f["markets"]):
            kind = kind_of(m["name"])
            if not kind or m["status"] != "open" or not m["isDisplayed"]:
                continue
            outs = [outcome(kind, names.get(p["selectionId"], ""), p["price"], event)
                    for p in f["prices"] if p["marketId"] == m["id"]]
            if len(outs) < 2 or None in outs:
                continue
            # Dabble can list one market twice under different rules, so keep each separate.
            event["bookmakers"].append({"key": f"dabble_au#{i}", "rule": m["name"], "markets": [
                {"key": kind, "last_update": now.isoformat(), "outcomes": outs}]})
    return matched
