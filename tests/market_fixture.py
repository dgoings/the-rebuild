"""Tiny made-up Sleeper objects for the player market tests. Nothing here comes from a real league: ids are short
strings ("L1", "U3", "1001"), names are "Player <code>"."""
import csv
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
