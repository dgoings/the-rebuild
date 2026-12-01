"""Tiny made-up Sleeper objects for the player market tests. Nothing here comes from a real league: ids are short
strings ("L1", "U3", "1001"), names are "Player <code>"."""
import csv
import json
import datetime as dt
import io

from tests.synth_league import CSV_HEADER

UTC = dt.timezone.utc


def ms(when):
    return int(when.timestamp() * 1000)


def values_csv(rows, superflex=True, date="2026-11-01", picks=None):
    """The feed's CSV. `rows` maps "Name|POS" to a value; the same value goes in both columns unless superflex is
    False, where the 1QB column gets it and the 2QB column gets 1."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_HEADER)
    for key, v in rows.items():
        name, pos = key.split("|")
        v1, v2 = (v, v) if superflex else (v, 1)
        w.writerow([name, pos, "ALP", 25, 2022, "", "", "", v1, v2, date, ""])
    for name, v in (picks or {}).items():
        w.writerow([name, "PICK", "", "", "", "", "", "", v, v, date, ""])
    return buf.getvalue()


def pdb(players):
    """{pid: (name, pos)} -> a Sleeper players table."""
    return {pid: {"player_id": pid, "full_name": name, "position": pos, "fantasy_positions": [pos], "birth_date": "2001-01-01"}
            for pid, (name, pos) in players.items()}


def league(lid, season, *, teams=12, superflex=True, rec=0.5, prev=None, status="complete", dynasty=True, te_prem=0.0):
    rp = ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX"] + (["SUPER_FLEX"] if superflex else []) + ["BN"] * 6
    return {"league_id": lid, "sport": "nfl", "season": str(season), "status": status, "name": f"Secret {lid}",
            "total_rosters": teams, "previous_league_id": prev,
            "settings": {"type": 2 if dynasty else 0, "playoff_week_start": 15},
            "scoring_settings": {"rec": rec, "bonus_rec_te": te_prem, "pass_td": 4},
            "roster_positions": rp}


def trade(created, sides, faab=None, status="complete", tid="T"):
    """`sides` maps a roster id to what it receives: player ids, or (season, round, original roster) picks.
    Two-team trades send each piece from the other side; with more sides, a piece's sender is given as
    (piece, from_rid)."""
    rids = list(sides)
    adds, drops, picks = {}, {}, []
    for rid, gets in sides.items():
        for g in gets:
            src = None
            if isinstance(g, tuple) and len(g) == 2 and not isinstance(g[0], int):
                g, src = g
            if src is None:
                src = next(r for r in rids if r != rid)
            if isinstance(g, tuple):
                ps, rnd, orig = g
                picks.append({"season": str(ps), "round": rnd, "roster_id": orig, "previous_owner_id": src, "owner_id": rid})
            else:
                adds[g] = rid
                drops[g] = src
    wb = [{"sender": s, "receiver": r, "amount": a} for s, r, a in (faab or [])]
    return {"type": "trade", "status": status, "transaction_id": tid, "roster_ids": rids, "created": ms(created),
            "adds": adds, "drops": drops, "draft_picks": picks, "waiver_budget": wb, "leg": 1,
            "creator": "U1", "metadata": {"note": "secret"}}


# ------------------------------------------------------------------ a small world for the scan
WORLD_SEASON = 2026
WORLD_PLAYERS = {"1001": ("Player Bix", "RB"), "1002": ("Player Cod", "WR"), "1003": ("Player Dap", "WR")}


def world():
    """Sleeper responses for a tiny snowball. Own league L1 (12T SF 0.5PPR, previous season L0). Manager U1 is also
    in L2 (same format, in season), L3 (10T 1QB dynasty) and L4 (redraft); U2 is in L5 (same format, pre-draft,
    previous season L5p complete); U3, met through L2, is only in L2. So the format pool is L2 and L5, the all pool
    is L3. Every in-window season has one trade of 1001 for 1002 in week 1."""
    when = dt.datetime(2026, 10, 1, 12, tzinfo=UTC)
    lg = {"L1": league("L1", 2026, prev="L0", status="in_season"), "L0": league("L0", 2025),
          "L2": league("L2", 2026, status="in_season"), "L3": league("L3", 2026, teams=10, superflex=False, status="in_season"),
          "L4": league("L4", 2026, dynasty=False, status="in_season"),
          "L5": league("L5", 2026, prev="L5p", status="pre_draft"), "L5p": league("L5p", 2025)}
    users = {"L1": ["U1", "U2"], "L2": ["U1", "U3"], "L3": ["U1"], "L4": ["U1"], "L5": ["U2"]}
    lists = {"U1": ["L1", "L2", "L3", "L4"], "U2": ["L1", "L5"], "U3": ["L2"]}
    texts = {"state/nfl": json.dumps({"season": "2026", "week": 12})}
    for lid, obj in lg.items():
        texts[f"league/{lid}"] = json.dumps(obj)
    for lid, us in users.items():
        texts[f"league/{lid}/users"] = json.dumps([{"user_id": u, "display_name": f"Manager {u}"} for u in us])
    for uid, ls in lists.items():
        texts[f"user/{uid}/leagues/nfl/{WORLD_SEASON}"] = json.dumps([lg[x] for x in ls])
    for k, lid in enumerate(["L1", "L0", "L2", "L3", "L5p"]):
        year = int(lg[lid]["season"])
        t = trade(when.replace(year=year) - dt.timedelta(days=k), {1: ["1001"], 2: ["1002"]}, tid=f"T{lid}")
        for w in range(1, 19):
            texts[f"league/{lid}/transactions/{w}"] = json.dumps([t] if w == 1 else [])
    return texts


def resolve(texts, step, max_steps=30):
    """Run a scan to done against `texts`, playing the browser: answer each missing key from `texts` or "null", and
    store what the scan reduced. Returns (steps, every missing key in order, the final answered map)."""
    answered, asked = {}, []
    for n in range(1, max_steps + 1):
        out = step(lambda k: answered.get(k))
        for lid, rec in out["reduced"].items():
            answered[f"market/season/{lid}"] = json.dumps(rec)
        for key, val in out.get("store", {}).items():
            answered[key] = json.dumps(val)
        asked += out["missing"]
        for k in out["missing"]:
            answered[k] = texts.get(k, "null")
        if out["done"]:
            return n, asked, answered, out
    raise AssertionError("scan did not finish")
