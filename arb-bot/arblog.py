"""Keep a CSV record of arbs found, and total the ones checked as real."""
import csv
import os
from datetime import datetime

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arb_log.csv")
FIELDS = ["id", "found", "starts", "match", "market", "bets", "total_bet", "profit", "real", "event_id"]


def read(path=PATH):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write(rows, path=PATH):
    with open(path + ".tmp", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    os.replace(path + ".tmp", path)


def add(hits, now, tz, path=PATH):
    """Save new arbs. The same bets on the same match count once, however often they are scanned."""
    rows = read(path)
    sides = lambda bets: sorted(b.split(" @ ")[0] for b in bets.split(" + "))
    known = {(r["event_id"], r["market"], *sides(r["bets"])) for r in rows}
    added = 0
    for h in hits:
        e, p = h["event"], h["plan"]
        bets = " + ".join(f"{app}: {label} @ {odds} ${stake:.2f}"
                          for (app, label, odds), stake in zip(h["legs"], p["stakes"]))
        key = (e["id"], h["kind"], *sides(bets))
        if key in known:
            continue
        known.add(key)
        added += 1
        start = datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
        rows.append({"id": max((int(r["id"]) for r in rows), default=0) + 1,
                     "found": f"{now.astimezone(tz):%Y-%m-%d %H:%M}",
                     "starts": f"{start.astimezone(tz):%Y-%m-%d %H:%M}",
                     "match": f"{e['home_team']} vs {e['away_team']}", "market": h["kind"], "bets": bets,
                     "total_bet": f"{p['spent']:.2f}", "profit": f"{p['worst']:.2f}",
                     "real": "", "event_id": e["id"]})
    if added:
        write(rows, path)
    return added


def mark(number, real, path=PATH):
    rows = read(path)
    for r in rows:
        if r["id"] == str(number):
            r["real"] = real
            write(rows, path)
            return
    raise ValueError(f"no arb numbered {number} in the log")


def summary(month, path=PATH):
    rows = [r for r in read(path) if r["found"].startswith(month)]
    out = [f"Arbs found in {month}: {len(rows)}"]
    for r in rows:
        out.append(f"\n#{r['id']} found {r['found']} | {r['match']} | starts {r['starts']}\n  {r['bets']}"
                   f"\n  Bet ${r['total_bet']}, profit ${r['profit']} | real: {r['real'] or 'not checked'}")
    out.append("")
    for value, label in (("yes", "Checked, real"), ("no", "Checked, not real"), ("", "Not checked")):
        group = [r for r in rows if r["real"] == value]
        out.append(f"{label}: {len(group)}, ${sum(float(r['profit']) for r in group):.2f}")
    return "\n".join(out)
