"""The shared trade market in SQL (D1 on Cloudflare, sqlite3 on a laptop and in tests). This module only builds
statements and reads rows handed to it; the hosts run them (`rebuild/crawler.py`'s I/O). Schema:
web/migrations/0001_market.sql. A statement is (sql, params tuple)."""
import datetime as dt
import os

from . import market
from .league import fmt_of
from .trade_history import snapshot_for, snapshot_values

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "migrations", "0001_market.sql")
PRICE_BATCH = 90    # unpriced trades read per round: pieces_sql and sides_sql bind one tid each, and D1 binds at most 100
STALE_INDEX_DAYS = 8   # DynastyProcess commits weekly: a trade this long after the newest snapshot waits for the index


def statements_for_season(rec, league, root, now_iso):
    """Upserts one reduced league-season (`market.reduce_season`) and its trades. Stored trades are never deleted or
    changed (a completed Sleeper trade does not change); the season row takes the latest status."""
    f = fmt_of(league)
    prev = league.get("previous_league_id")
    out = [("INSERT INTO league_season (lid, season, status, prev, root, family, dynasty, best_ball, superflex, teams, label, read_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (lid) DO UPDATE SET status = excluded.status, "
            "read_at = excluded.read_at, root = COALESCE(league_season.root, excluded.root)",
            (rec["lid"], rec["season"], rec["status"], str(prev) if prev else None, root, market.family_key(f),
             int(bool(f["dynasty"])), int(bool(f["best_ball"])), int(bool(f["superflex"])), rec["fmt"]["teams"],
             rec["fmt"]["label"], now_iso))]
    for t in rec["trades"]:
        if not t.get("tid"):
            continue
        out.append(("INSERT INTO trade (tid, lid, season, week, created) VALUES (?, ?, ?, ?, ?) ON CONFLICT (tid) DO NOTHING",
                    (t["tid"], rec["lid"], rec["season"], t["week"], t["created"])))
        for rid, side in t["sides"].items():
            out.append(("INSERT INTO side (tid, side, faab) VALUES (?, ?, ?) ON CONFLICT (tid, side) DO NOTHING",
                        (t["tid"], rid, int(side["faab"] or 0))))
            for k, g in enumerate(side["gets"]):
                pid, ps, rnd = (g["p"], None, None) if "p" in g else (None, g["pk"][0], g["pk"][1])
                out.append(("INSERT INTO piece (tid, side, idx, src, kind, pid, pick_season, pick_round) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                            "ON CONFLICT (tid, side, idx) DO NOTHING",
                            (t["tid"], rid, k, g["from"], "p" if pid else "pk", pid, ps, rnd)))
    return out


# Unpriced trades after the cursor (created, tid), oldest first: params (created, created, tid, limit).
UNPRICED_SQL = ("SELECT t.tid, t.lid, t.season, t.week, t.created, s.superflex, s.teams, s.label "
                "FROM trade t JOIN league_season s ON s.lid = t.lid WHERE t.priced = 0 "
                "AND (t.created > ? OR (t.created = ? AND t.tid > ?)) ORDER BY t.created, t.tid LIMIT ?")


def pieces_sql(n):
    return (f"SELECT tid, side, idx, src, kind, pid, pick_season, pick_round FROM piece WHERE tid IN ({','.join('?' * n)}) "
            "ORDER BY tid, side, idx")


def sides_sql(n):
    return f"SELECT tid, side, faab FROM side WHERE tid IN ({','.join('?' * n)})"


def assemble(trades, pieces, sides):
    """[(season record, trade)] in `reduce_season`'s shape, from rows of UNPRICED_SQL, pieces_sql and sides_sql."""
    by_tid = {}
    for t in trades:
        by_tid[t["tid"]] = ({"lid": t["lid"], "season": t["season"], "fmt": {"superflex": bool(t["superflex"]), "teams": t["teams"], "label": t["label"]}},
                            {"tid": t["tid"], "week": t["week"], "created": t["created"], "sides": {}})
    for sd in sides:
        by_tid[sd["tid"]][1]["sides"][sd["side"]] = {"gets": [], "faab": sd["faab"]}
    for p in pieces:
        side = by_tid[p["tid"]][1]["sides"].setdefault(p["side"], {"gets": [], "faab": 0})
        g = {"p": p["pid"]} if p["kind"] == "p" else {"pk": [p["pick_season"], p["pick_round"]]}
        g["from"] = p["src"]
        side["gets"].append(g)
    return [by_tid[t["tid"]] for t in trades]


def unpriced(all_rows, limit=PRICE_BATCH):
    """The first `limit` unpriced trades, through a synchronous `all_rows(sql, params)` (tests and tools)."""
    trades = all_rows(UNPRICED_SQL, (-1, -1, "", limit))
    if not trades:
        return []
    tids = tuple(t["tid"] for t in trades)
    return assemble(trades, all_rows(pieces_sql(len(tids)), tids), all_rows(sides_sql(len(tids)), tids))


def _when(t):
    return dt.datetime.fromtimestamp(t["created"] / 1000, tz=dt.timezone.utc)


def needed_shas(pairs, index):
    """Snapshot shas the unpriced `pairs` need, in first-use order."""
    out = []
    for _, t in pairs:
        sd = snapshot_for(index, _when(t))
        if sd and sd[1] not in out:
            out.append(sd[1])
    return out


def _stale(index, t):
    """True when the index may be missing the snapshot for trade `t`: it is empty (it could not be read) or ends
    more than STALE_INDEX_DAYS before the trade. Pricing then would fix the trade at an older week's values for good."""
    if not index:
        return True
    newest = dt.datetime.strptime(index[-1][0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    return _when(t) > newest + dt.timedelta(days=STALE_INDEX_DAYS)


def price_statements(pairs, pdb, index, snapshots):
    """Prices `pairs` (from `unpriced`) at the values of each trade's week. `snapshots` maps sha -> CSV text; a trade
    whose snapshot text is missing, or that the index may not reach yet (`_stale`), stays unpriced for a later run.
    A trade from before the feed began is marked priced with no values."""
    out, cache = [], {}
    for s, t in pairs:
        if _stale(index, t):
            continue
        sd = snapshot_for(index, _when(t))
        if sd is None:
            out.append(("UPDATE trade SET priced = 1 WHERE tid = ?", (t["tid"],)))
            continue
        if sd[1] not in snapshots:
            continue
        key = (sd[1], s["fmt"]["superflex"])
        if key not in cache:
            cache[key] = snapshot_values(snapshots[sd[1]], s["fmt"]["superflex"], sd[0])
        values, ratios, _ = market.trade_ratios(s, t, pdb, cache[key])
        for (rid, k), v in values.items():
            out.append(("UPDATE piece SET value_then = ? WHERE tid = ? AND side = ? AND idx = ?", (int(v), t["tid"], rid, k)))
        for rid, pid, ratio in ratios:
            out.append(("INSERT INTO player_price (tid, pid, ratio, created) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (tid, pid) DO UPDATE SET ratio = excluded.ratio",
                        (t["tid"], pid, round(ratio, 4), t["created"])))
        out.append(("UPDATE trade SET priced = 1 WHERE tid = ?", (t["tid"],)))
    return out
