"""The player market: what a player fetches this week, read from trades across many Sleeper leagues.

Each league-season is reduced to its completed trades (`reduce_season`): dates, the league's format, the pieces that
moved and who sent them, with no names or user ids. A player is priced from those (`price_player`): for every trade
that brought him to a side, that side's ratio is what it gave over what it got, both at the DynastyProcess values of
the trade's week in that league's own format (Superflex or 1QB column). The ratios are combined as a recency-weighted
median and carried onto today's value in the owner's format. Pure functions: no network, disk or clock."""
import datetime as dt
import json

from .league import fmt_of, same_family
from .trade_history import player_name, player_value, snapshot_for, snapshot_values
from .values import Values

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


def family_key(f):
    """A text key for `fmt_of` output: two formats get the same key exactly when `league.same_family` holds between them
    (best-ball leagues are kept out of the market separately)."""
    kind = "dyn" if f["dynasty"] else "keep" if f["keeper"] else "red"
    return f"{f['teams']}|{'sf' if f['superflex'] else '1qb'}|{round(float(f['rec']), 2):g}|{'tep' if f['te_prem'] else 'no'}|{kind}"


def reduce_season(league, weeks):
    """One league-season as the market keeps it. `league` is Sleeper's league object, `weeks` the transaction lists
    of weeks 1-18 (a missing week is an empty list). Completed trades only; no names, user ids or notes."""
    f = fmt_of(league)
    trades = []
    for week, txs in enumerate(weeks, start=1):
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
            trades.append({"tid": str(t.get("transaction_id") or ""), "week": week, "created": int(t["created"]), "sides": sides})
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


def piece_value(v, pdb, g, s):
    """A received piece's value in `v`: a player by name, a pick at the mid slot of its round in league-season `s`."""
    if "p" in g:
        return player_value(v, pdb, g["p"])
    ps, rnd = g["pk"]
    n = s["fmt"]["teams"]
    return v.pick(ps, rnd, (n + 1) // 2, n, s["season"], ps == s["season"])


def trade_ratios(s, t, pdb, then):
    """Prices one trade of league-season `s` at its week's values `then` (None when that week's snapshot is unknown).
    Returns (values, ratios, skipped): values maps (receiving roster id, piece index) to the piece's value; ratios lists
    (receiving roster id, player id, gave / got) for every received player that can be priced; skipped counts the
    received players that cannot. No snapshot, an empty one, or picks moved with no pick rows skip the whole trade;
    FAAB on the receiving side, a player worth under MIN_PLAYER_VALUE that week, or a side worth 0 skip that player.
    In 3+ team trades what a side gave is what left it (each piece's `from`)."""
    received = [(rid, g["p"]) for rid, side in t["sides"].items() for g in side["gets"] if "p" in g]
    has_picks = any("pk" in g for x in t["sides"].values() for g in x["gets"])
    if then is None or not then.players or (has_picks and not then.picks):
        return {}, [], len(received)
    values = {(rid, k): piece_value(then, pdb, g, s) for rid, side in t["sides"].items() for k, g in enumerate(side["gets"])}
    ratios, skipped = [], 0
    for rid, side in t["sides"].items():
        if len(t["sides"]) > 2:
            gave_keys = [(r, k) for r, x in t["sides"].items() for k, g in enumerate(x["gets"]) if g["from"] == rid]
        else:
            gave_keys = [(r, k) for r, x in t["sides"].items() if r != rid for k in range(len(x["gets"]))]
        got = sum(values[(rid, k)] for k in range(len(side["gets"])))
        gave = sum(values[x] for x in gave_keys)
        for k, g in enumerate(side["gets"]):
            if "p" not in g:
                continue
            if side["faab"] or values[(rid, k)] < MIN_PLAYER_VALUE or not got or not gave:
                skipped += 1
                continue
            ratios.append((rid, g["p"], gave / got))
    return values, ratios, skipped


def price_player(seasons, own_lids, pdb, values_now, index, snapshots, pid, now, years):
    """What `pid` fetches this week, from the reduced `seasons`. `own_lids` are the owner's league's season ids
    (their rows read "your league"); `values_now` is today's feed in the owner's format; `index` and `snapshots`
    (sha -> CSV text) price each trade at its week; `now` is an aware UTC datetime."""
    cache = {}

    def then_values(sha, date, superflex):
        if (sha, superflex) not in cache:
            cache[(sha, superflex)] = snapshot_values(snapshots[sha], superflex, date)
        return cache[(sha, superflex)]

    def label(g):
        return player_name(pdb, g["p"]) if "p" in g else f"{g['pk'][0]} R{g['pk'][1]}"

    rows, skipped = [], 0
    for s, t, rid in _his_trades(seasons, pid, now, years):
        when = _when(t["created"])
        sd = snapshot_for(index, when)
        then = then_values(sd[1], sd[0], s["fmt"]["superflex"]) if sd and sd[1] in snapshots else None
        _, ratios, _ = trade_ratios(s, t, pdb, then)
        ratio = next((r for r_rid, p, r in ratios if r_rid == rid and p == pid), None)
        if ratio is None:
            skipped += 1
            continue
        side = t["sides"][rid]
        if len(t["sides"]) > 2:
            gave_items = [g for x in t["sides"].values() for g in x["gets"] if g["from"] == rid]
        else:
            gave_items = [g for r, x in t["sides"].items() if r != rid for g in x["gets"]]
        age = (now - when).total_seconds() / 86400
        rows.append({"date": when.strftime("%Y-%m-%d"), "where": "your league" if s["lid"] in own_lids else s["fmt"]["label"],
                     "got": [label(g) for g in side["gets"]], "gave": [label(g) for g in gave_items],
                     "ratio": round(ratio, 2), "weight": round(0.5 ** (age / HALF_LIFE_DAYS), 4), "_t": t["created"]})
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


# ------------------------------------------------------------------ the scan, one step at a time
# The browser runs the scan as a loop: each step reads what has been fetched so far through `lookup` and names the
# keys it still lacks. `lookup(key)` is the text of a resolved key, the literal text "null" for a key the browser
# tried and found absent (a store miss, a 404, a request that kept failing), or None for a key not tried yet. Keys
# under market/ are the browser's own store: market/pool/<scope> (the leagues discovery found), market/seasons/<scope>
# (every in-window league-season of the scan), market/season/<lid> (one reduced league-season).
MAX_KEYS = 400             # keys one step asks for at most
MAX_DISCOVERY_USERS = 1500 # managers whose league lists discovery reads at most: it keeps what it found by then
OUT_OF_SCOPE_USERS = 200   # discovery follows leagues outside the scope only while it has read fewer managers than this
STATUSES = ("in_season", "complete", "pre_draft", "drafting")
_MISSING = object()


class Keys:
    """A lookup that records the keys not tried yet. `get` answers parsed JSON, None for an absent key, or _MISSING."""

    def __init__(self, lookup):
        self._lookup = lookup
        self.missing = []
        self._asked = set()

    def get(self, key):
        text = self._lookup(key)
        if text is None:
            if key not in self._asked:
                self._asked.add(key)
                self.missing.append(key)
            return _MISSING
        return None if text == "null" else json.loads(text)

    def text(self, key):
        """The raw text of a key (a CSV), None when absent, or _MISSING."""
        text = self._lookup(key)
        if text is None:
            self.get(key)
            return _MISSING
        return None if text == "null" else text

    def full(self):
        return len(self.missing) >= MAX_KEYS


def in_scope(own_fmt, lg, scope):
    """A league the market takes: an NFL league that is playing, finished or about to draft (pre-draft leagues are
    walked back to their finished seasons), in the owner's format family for scope "format", or a dynasty league of
    any other format for scope "all"."""
    if not isinstance(lg, dict) or lg.get("sport") != "nfl" or lg.get("status") not in STATUSES:
        return False
    f = fmt_of(lg)
    fam = same_family(own_fmt, f)
    return fam if scope == "format" else bool(f["dynasty"] and not fam and not f["best_ball"])


def _discover(keys, league_id, own_fmt, scope, season_now):
    """The leagues of the pool in the order found, or None while responses are still missing. Level by level from the
    owner's league: its managers' leagues, then the managers of the leagues in scope (of the others when a level
    finds none in scope, while few managers have been read), until TARGET_LEAGUES are found, MAX_DISCOVERY_USERS
    managers have been read, or nobody is left."""
    users = keys.get(f"league/{league_id}/users")
    if users is _MISSING:
        return None
    seen_users = {u.get("user_id") for u in users or []}
    frontier = [u.get("user_id") for u in users or [] if u.get("user_id")]
    seen_leagues, matched, read = {league_id}, [], 0
    while frontier and len(matched) < TARGET_LEAGUES and read < MAX_DISCOVERY_USERS:
        frontier = frontier[:MAX_DISCOVERY_USERS - read]
        read += len(frontier)
        lists = [keys.get(f"user/{uid}/leagues/nfl/{season_now}") for uid in frontier]
        if any(x is _MISSING for x in lists):
            return None
        found_in, found_out = [], []
        for leagues in lists:
            for lg in leagues or []:
                lid = str((lg or {}).get("league_id"))
                if lid in seen_leagues:
                    continue
                seen_leagues.add(lid)
                if in_scope(own_fmt, lg, scope):
                    if len(matched) < TARGET_LEAGUES:
                        matched.append(lid)
                    found_in.append(lid)
                elif isinstance(lg, dict) and lg.get("sport") == "nfl":
                    found_out.append(lid)
        if len(matched) >= TARGET_LEAGUES or read >= MAX_DISCOVERY_USERS:
            break
        follow = found_in or (found_out if read < OUT_OF_SCOPE_USERS else [])
        members = [keys.get(f"league/{lid}/users") for lid in follow]
        if any(x is _MISSING for x in members):
            return None
        frontier = []
        for us in members:
            for u in us or []:
                uid = u.get("user_id")
                if uid and uid not in seen_users:
                    seen_users.add(uid)
                    frontier.append(uid)
    return matched


def _lineage(keys, root, season_now, years):
    """[(lid, league object)] for `root` and its earlier seasons back to season_now - years, and whether the walk
    reached its end (False while a league is still missing)."""
    out, lid = [], root
    while lid and lid != "0":
        lg = keys.get(f"league/{lid}")
        if lg is _MISSING:
            return out, False
        if not lg or int(lg.get("season") or 0) < season_now - years:
            break
        out.append((lid, lg))
        lid = lg.get("previous_league_id")
        lid = str(lid) if lid else None
    return out, True


def scan_step(lookup, league_id, scope, years, season_now):
    """One step of the scan for the owner's league `league_id`: {"missing": keys still to resolve, at most MAX_KEYS;
    "reduced": {lid: reduce_season record} for seasons whose weeks are all in; "store": {market key: value} to keep;
    "done": nothing left to resolve; "progress": {found, target, seasons_done, seasons_total, phase}}."""
    keys = Keys(lookup)
    progress = {"found": 0, "target": TARGET_LEAGUES, "seasons_done": 0, "seasons_total": 0, "phase": "discover"}

    def finish(reduced=None, store=None):
        return {"missing": keys.missing[:MAX_KEYS], "reduced": reduced or {}, "store": store or {},
                "done": not keys.missing, "progress": progress}

    own = keys.get(f"league/{league_id}")
    if own is _MISSING or own is None:
        return finish()
    own_fmt = fmt_of(own)
    store = {}
    pool = keys.get(f"market/pool/{scope}")
    if pool is _MISSING:
        return finish()
    if pool is None:
        lids = _discover(keys, league_id, own_fmt, scope, season_now)
        if lids is None:
            return finish()
        pool = {"lids": lids}
        store[f"market/pool/{scope}"] = pool
    progress["found"] = len(pool["lids"])

    progress["phase"] = "seasons"
    seasons, own_lids, complete = [], [], True
    for k, root in enumerate([league_id] + [x for x in pool["lids"] if x != league_id]):
        got, ended = _lineage(keys, root, season_now, years)
        complete = complete and ended
        seasons += got
        if k == 0:
            own_lids = [lid for lid, _ in got]
        if keys.full():
            break
    progress["seasons_total"] = len(seasons)

    reduced, done = {}, 0
    for lid, lg in seasons:
        rec = keys.get(f"market/season/{lid}")
        if rec is _MISSING:
            continue
        if rec is not None:
            done += 1
            continue
        if keys.full():
            continue
        weeks = [keys.get(f"league/{lid}/transactions/{w}") for w in range(1, WEEKS + 1)]
        if not any(w is _MISSING for w in weeks):
            reduced[lid] = reduce_season(lg, weeks)
            done += 1
    progress["seasons_done"] = done
    if seasons:
        progress["phase"] = "trades"
    complete = complete and not keys.missing
    store[f"market/seasons/{scope}"] = {"lids": [lid for lid, _ in seasons], "own": own_lids, "complete": complete}
    return finish(reduced, store)


# ------------------------------------------------------------------ one player, from what the scan stored
def player_lookup(lookup, league_id, pid, scope, years, now):
    """{"missing": keys} while keys are still unresolved, then {"ok": True, "result": price_player's result plus
    "partial" (the market is still being built, or part of it could not be read) and "leagues" (leagues in the
    market)}, or {"ok": False, "message"}. Scope "all" reads both pools."""
    keys = Keys(lookup)
    own = keys.get(f"league/{league_id}")
    pdb = keys.get("players")
    values_csv = keys.text("values_csv")
    index = keys.get("snapshot_index")
    scopes = ["format", "all"] if scope == "all" else ["format"]
    lists = [keys.get(f"market/seasons/{sc}") for sc in scopes]
    pools = [keys.get(f"market/pool/{sc}") for sc in scopes]
    if keys.missing:
        return {"missing": keys.missing[:MAX_KEYS]}
    if not own:
        return {"ok": False, "message": f"League {league_id} was not found on Sleeper."}
    if not values_csv:
        return {"ok": False, "message": "Could not load today's values."}
    lids, own_lids = [], set()
    for x in lists:
        for lid in (x or {}).get("lids") or []:
            if lid not in lids:
                lids.append(lid)
        own_lids.update((x or {}).get("own") or [])
    records = [keys.get(f"market/season/{lid}") for lid in lids]
    if keys.missing:
        return {"missing": keys.missing[:MAX_KEYS]}
    seasons = [r for r in records if r]
    shas = needed_snapshot_shas(seasons, index or [], pid, now, years)
    texts = {sha: keys.text(f"snapshot/{sha}") for sha in shas}
    if keys.missing:
        return {"missing": keys.missing[:MAX_KEYS]}
    values_now = Values.from_csv(values_csv, fmt_of(own)["superflex"])
    result = price_player(seasons, own_lids, pdb or {}, values_now, index or [], {k: v for k, v in texts.items() if v},
                          pid, now, years)
    partial = (any(x is None or not x.get("complete") for x in lists) or any(r is None for r in records))
    result.update({"partial": bool(partial), "leagues": len({lid for p in pools for lid in (p or {}).get("lids") or []})})
    return {"ok": True, "result": result}
