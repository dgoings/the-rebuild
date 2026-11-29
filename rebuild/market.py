"""The player market: what a player fetches this week, read from trades across many Sleeper leagues.

Each league-season is reduced to its completed trades (`reduce_season`): dates, the league's format, the pieces that
moved and who sent them, with no names or user ids. A player is priced from those (`price_player`): for every trade
that brought him to a side, that side's ratio is what it gave over what it got, both at the DynastyProcess values of
the trade's week in that league's own format (Superflex or 1QB column). The ratios are combined as a recency-weighted
median and carried onto today's value in the owner's format. Pure functions: no network, disk or clock."""
import datetime as dt

from .league import fmt_of
from .trade_history import player_name, player_value, snapshot_for, snapshot_values

TARGET_LEAGUES = 150       # leagues (lineages) a scan looks for, per scope
FEW_TRADES = 5             # under this many trades the headline says it is a rough read
HALF_LIFE_DAYS = 120       # a trade's weight halves every 120 days
MIN_PLAYER_VALUE = 500     # a player worth less than this the week of a trade says nothing about his price
YEARS_DEFAULT = 2
YEARS_OLDER = 5
WEEKS = 18


# ------------------------------------------------------------------ one league-season, reduced
def _rec_label(rec):
    if rec == 0:
        return "standard"
    if rec == 1:
        return "PPR"
    return f"{rec:g}PPR"


def format_label(lg):
    f = fmt_of(lg)
    label = f"{f['teams']}T {'SF' if f['superflex'] else '1QB'} {_rec_label(f['rec'])}"
    return label + (" TEP" if f["te_prem"] else "")


def reduce_season(league, weeks):
    """One league-season as the market keeps it. `league` is Sleeper's league object, `weeks` the transaction lists
    of weeks 1-18 (a missing week is an empty list). Completed trades only; no names, user ids or notes."""
    f = fmt_of(league)
    trades = []
    for txs in weeks:
        for t in txs or []:
            if t.get("type") != "trade" or t.get("status") != "complete":
                continue
            sides = {str(rid): {"gets": [], "faab": 0} for rid in t.get("roster_ids") or []}
            drops = t.get("drops") or {}
            for pid, rid in (t.get("adds") or {}).items():
                if str(rid) in sides:
                    src = drops.get(pid)
                    sides[str(rid)]["gets"].append({"p": pid, "from": None if src is None else str(src)})
            for pk in t.get("draft_picks") or []:
                rid = str(pk.get("owner_id"))
                if rid in sides:
                    src = pk.get("previous_owner_id")
                    sides[rid]["gets"].append({"pk": [int(pk["season"]), int(pk["round"])], "from": None if src is None else str(src)})
            for wb in t.get("waiver_budget") or []:
                for who in (wb.get("sender"), wb.get("receiver")):
                    if str(who) in sides:
                        sides[str(who)]["faab"] += wb.get("amount") or 0
            trades.append({"created": int(t["created"]), "sides": sides})
    trades.sort(key=lambda t: t["created"])
    return {"lid": str(league["league_id"]), "season": int(league["season"]), "status": league.get("status") or "",
            "fmt": {"superflex": f["superflex"], "teams": f["teams"] or 12, "label": format_label(league)}, "trades": trades}


# ------------------------------------------------------------------ one player, priced
def _when(ms):
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc)


def _in_window(created_ms, now, years):
    when = _when(created_ms)
    return now - dt.timedelta(days=years * 365.25) <= when <= now


def _his_trades(seasons, pid, now, years):
    """(season record, trade, receiving roster id) for every trade in the window that brought `pid` to a side."""
    for s in seasons:
        for t in s["trades"]:
            if not _in_window(t["created"], now, years):
                continue
            for rid, side in t["sides"].items():
                if any(g.get("p") == pid for g in side["gets"]):
                    yield s, t, rid


def needed_snapshot_shas(seasons, index, pid, now, years):
    """Snapshot shas `price_player` reads for `pid`, in first-use order."""
    out = []
    for _, t, _ in _his_trades(seasons, pid, now, years):
        sd = snapshot_for(index, _when(t["created"]))
        if sd and sd[1] not in out:
            out.append(sd[1])
    return out


def weighted_median(pairs):
    """The value at which the cumulative weight first reaches half the total, `pairs` being (value, weight)."""
    pairs = sorted(pairs)
    half = sum(w for _, w in pairs) / 2
    cum = 0.0
    for v, w in pairs:
        cum += w
        if cum >= half:
            return v
    return pairs[-1][0]


def price_player(seasons, own_lids, pdb, values_now, index, snapshots, pid, now, years):
    """What `pid` fetches this week, from the reduced `seasons`. `own_lids` are the owner's league's season ids
    (their rows read "your league"); `values_now` is today's feed in the owner's format; `index` and `snapshots`
    (sha -> CSV text) price each trade at its week; `now` is an aware UTC datetime."""
    cache = {}

    def then_values(sha, date, superflex):
        if (sha, superflex) not in cache:
            cache[(sha, superflex)] = snapshot_values(snapshots[sha], superflex, date)
        return cache[(sha, superflex)]

    def piece(v, g, s):
        if "p" in g:
            return player_value(v, pdb, g["p"])
        ps, rnd = g["pk"]
        n = s["fmt"]["teams"]
        return v.pick(ps, rnd, (n + 1) // 2, n, s["season"], ps == s["season"])

    def label(g):
        return player_name(pdb, g["p"]) if "p" in g else f"{g['pk'][0]} R{g['pk'][1]}"

    rows, skipped = [], 0
    for s, t, rid in _his_trades(seasons, pid, now, years):
        when = _when(t["created"])
        sd = snapshot_for(index, when)
        side = t["sides"][rid]
        has_picks = any("pk" in g for x in t["sides"].values() for g in x["gets"])
        then = then_values(sd[1], sd[0], s["fmt"]["superflex"]) if sd and sd[1] in snapshots else None
        if then is None or not then.players or (has_picks and not then.picks) or side["faab"]:
            skipped += 1
            continue
        if player_value(then, pdb, pid) < MIN_PLAYER_VALUE:
            skipped += 1
            continue
        got_items = side["gets"]
        if len(t["sides"]) > 2:
            gave_items = [g for x in t["sides"].values() for g in x["gets"] if g["from"] == rid]
        else:
            gave_items = [g for r, x in t["sides"].items() if r != rid for g in x["gets"]]
        got = sum(piece(then, g, s) for g in got_items)
        gave = sum(piece(then, g, s) for g in gave_items)
        if not got or not gave:
            skipped += 1
            continue
        age = (now - when).total_seconds() / 86400
        rows.append({"date": when.strftime("%Y-%m-%d"), "where": "your league" if s["lid"] in own_lids else s["fmt"]["label"],
                     "got": [label(g) for g in got_items], "gave": [label(g) for g in gave_items],
                     "ratio": round(gave / got, 2), "weight": round(0.5 ** (age / HALF_LIFE_DAYS), 4), "_t": t["created"]})
    rows.sort(key=lambda r: r["_t"], reverse=True)
    for r in rows:
        del r["_t"]
    dp_now = player_value(values_now, pdb, pid)
    n = len(rows)
    fetch = gap = None
    if n and dp_now:
        fetch = round(dp_now * weighted_median([(r["ratio"], r["weight"]) for r in rows]))
        gap = round((fetch / dp_now - 1) * 100)
    p = pdb.get(pid) or {}
    return {"pid": pid, "name": player_name(pdb, pid), "pos": p.get("position") or "?", "dp_now": dp_now, "fetch": fetch,
            "gap_pct": gap, "n": n, "few": n < FEW_TRADES, "skipped": skipped, "rows": rows}
