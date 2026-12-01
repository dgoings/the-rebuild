"""The shared market crawl: fills the D1 market (web/migrations/0001_market.sql) from Sleeper, once from a laptop
(web/scripts/backfill_market.py) and then daily from a Cloudflare Workflow (crawler/src/entry.py).

Everything here is async over a small I/O object the host supplies, so the same code runs in CPython tests, on a
laptop and in a Python Worker:
    await io.get(key)          -> response text, or None (absent, or it kept failing)
    await io.all(sql, params)  -> [dict] rows
    await io.run(statements)   -> None; statements are (sql, params) pairs, run in order
Keys are PR #9's: Sleeper paths (league/<id>, league/<id>/users, league/<id>/transactions/<w>,
user/<uid>/leagues/nfl/<season>, state/nfl), plus players, snapshot_index, snapshot/<sha> and values_csv (url_for).
No network, disk or clock of its own."""
import asyncio
import datetime as dt
import json

from . import market, market_store as ms
from .trade_history import player_name, player_value
from .values import Values

SLEEPER = "https://api.sleeper.app/v1/"
VALUES_URL = "https://raw.githubusercontent.com/dynastyprocess/data/master/files/values.csv"   # as web/src/data/feeds.ts
POOL_DAYS = 7          # a discovery pool is rebuilt after this many days
LIST_YEARS = market.YEARS_DEFAULT
PICK_YEARS_AHEAD = 3   # future pick seasons priced today
ROUNDS = 5


def url_for(key, site):
    """Where a key is fetched from. `site` is the site's own origin (it serves the trimmed player table and the
    snapshot index under /data/)."""
    if key == "players":
        return f"{site}/data/players.json"
    if key == "snapshot_index":
        return f"{site}/data/snapshot_index.json"
    if key == "values_csv":
        return VALUES_URL
    if key.startswith("snapshot/"):
        return f"https://raw.githubusercontent.com/dynastyprocess/data/{key[len('snapshot/'):]}/files/values.csv"
    return SLEEPER + key


def _iso(now):
    return now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _json(io, key):
    text = await io.get(key)
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


async def _season_now(io):
    state = await _json(io, "state/nfl") or {}
    return int(state.get("season") or 0), min(18, max(1, int(state.get("week") or 1)))


async def _kv(io, key):
    rows = await io.all("SELECT v, at FROM kv WHERE k = ?", (key,))
    return rows[0] if rows else None


def _kv_put(key, value, now):
    return ("INSERT INTO kv (k, v, at) VALUES (?, ?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v, at = excluded.at",
            (key, value, _iso(now)))


async def _fetch_all(io, keys):
    texts = await asyncio.gather(*(io.get(k) for k in keys))
    return dict(zip(keys, texts))


# ------------------------------------------------------------------ pricing what was stored
async def price_pending(io):
    """Prices every unpriced trade it can, oldest first. Returns how many trades it priced."""
    index = await _json(io, "snapshot_index") or []
    pdb = await _json(io, "players") or {}
    done, cursor = 0, (-1, "")
    while True:
        trades = await io.all(ms.UNPRICED_SQL, (cursor[0], cursor[0], cursor[1], ms.PRICE_BATCH))
        if not trades:
            return done
        tids = tuple(t["tid"] for t in trades)
        pieces = await io.all(ms.pieces_sql(len(tids)), tids)
        sides = await io.all(ms.sides_sql(len(tids)), tids)
        pairs = ms.assemble(trades, pieces, sides)
        shas = ms.needed_shas(pairs, index)
        texts = {k[len("snapshot/"):]: v for k, v in (await _fetch_all(io, [f"snapshot/{s}" for s in shas])).items() if v}
        stmts = ms.price_statements(pairs, pdb, index, texts)
        await io.run(stmts)
        done += sum(1 for sql, _ in stmts if sql.startswith("UPDATE trade"))
        cursor = (trades[-1]["created"], trades[-1]["tid"])


# ------------------------------------------------------------------ discovery
async def discover(io, seed, scope, now, years=market.YEARS_OLDER):
    """Runs PR #9's scan from league `seed` for `scope` ("format" or "all") and stores every league-season it reaches
    that is not stored yet. The pool (which leagues the scan found) is kept for POOL_DAYS. Returns
    {"seasons_new", "calls"}."""
    season_now, _ = await _season_now(io)
    pool = await _kv(io, f"pool/{seed}/{scope}")
    fresh_pool = pool and pool["at"] >= _iso(now - dt.timedelta(days=POOL_DAYS))
    stored = {r["lid"] for r in await io.all("SELECT lid FROM league_season", ())}
    memo = {f"market/pool/{scope}": pool["v"] if fresh_pool else "null"}
    seasons_new = calls = 0
    held = 0
    for _ in range(10000):
        out = market.scan_step(memo.get, seed, scope, years, season_now)
        stmts = []
        for lid, rec in out["reduced"].items():
            stmts += ms.statements_for_season(rec, json.loads(memo[f"league/{lid}"]), seed, _iso(now))
            memo[f"market/season/{lid}"] = "{}"
            for w in range(1, market.WEEKS + 1):   # a stored season's weeks are never read again
                memo.pop(f"league/{lid}/transactions/{w}", None)
            seasons_new += 1
        for key, value in out["store"].items():
            memo[key] = json.dumps(value)
            if key == f"market/pool/{scope}" and not fresh_pool:
                stmts.append(_kv_put(f"pool/{seed}/{scope}", json.dumps(value), now))
                fresh_pool = True
        if fresh_pool:   # with the pool in hand the scan never reads managers or their league lists again
            for key in [k for k in memo if k.startswith("user/") or k.endswith("/users")]:
                del memo[key]
        held = max(held, len(memo))
        if stmts:
            await io.run(stmts)
        if out["done"]:
            break
        sleeper = []
        for key in out["missing"]:
            if key.startswith("market/season/"):
                memo[key] = "{}" if key[len("market/season/"):] in stored else "null"
            elif key.startswith("market/"):
                memo[key] = "null"
            else:
                sleeper.append(key)
        calls += len(sleeper)
        for key, text in (await _fetch_all(io, sleeper)).items():
            memo[key] = text if text is not None else "null"
    await price_pending(io)
    return {"seasons_new": seasons_new, "calls": calls, "held": held}


async def discovery_due(io, now):
    row = await _kv(io, "discovered_at")
    return not row or row["at"] < _iso(now - dt.timedelta(days=POOL_DAYS))


async def mark_discovered(io, now):
    await io.run([_kv_put("discovered_at", _iso(now), now)])


# ------------------------------------------------------------------ the daily refresh
async def refresh(io, now):
    """Re-reads every stored league-season that is not complete: its league object and the weeks that can still
    change (week 1, where off-season trades land, and the current NFL week and the one before). A season that has
    turned complete is read in full once, then frozen. A week that cannot be read leaves the stored trades alone and
    the season not complete, so it is tried again tomorrow. Returns {"seasons", "calls"}."""
    _, week = await _season_now(io)
    rows = await io.all("SELECT lid, status, prev FROM league_season WHERE status != 'complete'", ())
    calls = 0
    for row in rows:
        lid = row["lid"]
        lg = await _json(io, f"league/{lid}")
        calls += 1
        if not lg:
            continue
        status = lg.get("status") or row["status"]
        wanted = range(1, market.WEEKS + 1) if status == "complete" else sorted({1, max(1, week - 1), week})
        texts = await _fetch_all(io, [f"league/{lid}/transactions/{w}" for w in wanted])
        calls += len(wanted)
        weeks = [[] for _ in range(market.WEEKS)]
        failed = False
        for w in wanted:
            text = texts[f"league/{lid}/transactions/{w}"]
            if text is None:
                failed = True
                continue
            weeks[w - 1] = json.loads(text) or []
        rec = market.reduce_season(lg, weeks)
        if failed and status == "complete":
            rec["status"] = row["status"]
        await io.run(ms.statements_for_season(rec, lg, None, _iso(now)))
    await price_pending(io)
    return {"seasons": len(rows), "calls": calls}


# ------------------------------------------------------------------ today's values and the lists
async def reprice_now(io, now):
    """Today's values for every player in a stored trade (both columns), and future picks at the mid slot for every
    league size stored."""
    csv_text = await io.get("values_csv")
    pdb = await _json(io, "players") or {}
    if not csv_text:
        return
    season_now, _ = await _season_now(io)
    sf, one = Values.from_csv(csv_text, True), Values.from_csv(csv_text, False)
    pids = [r["pid"] for r in await io.all("SELECT DISTINCT pid FROM piece WHERE pid IS NOT NULL", ())]
    stmts = []
    for pid in pids:
        p = pdb.get(pid) or {}
        stmts.append(("INSERT INTO player (pid, name, pos, sf, oneqb) VALUES (?, ?, ?, ?, ?) ON CONFLICT (pid) DO UPDATE SET "
                      "name = excluded.name, pos = excluded.pos, sf = excluded.sf, oneqb = excluded.oneqb",
                      (pid, player_name(pdb, pid), p.get("position") or "?", player_value(sf, pdb, pid), player_value(one, pdb, pid))))
    teams = [r["teams"] for r in await io.all("SELECT DISTINCT teams FROM league_season", ())]
    # Upsert, then drop past seasons: a run that fails part way leaves yesterday's values, never none.
    for n in teams:
        for flag, v in ((1, sf), (0, one)):
            for ps in range(season_now + 1, season_now + 1 + PICK_YEARS_AHEAD):
                for rnd in range(1, ROUNDS + 1):
                    stmts.append(("INSERT INTO pick_value (season, round, teams, superflex, value) VALUES (?, ?, ?, ?, ?) "
                                  "ON CONFLICT (season, round, teams, superflex) DO UPDATE SET value = excluded.value",
                                  (ps, rnd, n, flag, int(v.pick(ps, rnd, (n + 1) // 2, n, season_now, False)))))
    stmts.append(("DELETE FROM pick_value WHERE season <= ?", (season_now,)))
    stmts.append(_kv_put("now_at", _iso(now), now))
    await io.run(stmts)


async def compute_lists(io, now):
    """Rewrites market_list: per format family and for "all" (every dynasty league that is not best ball), each
    player's recency-weighted median ratio over the last LIST_YEARS years and how many priced trades it rests on."""
    cutoff = int((now - dt.timedelta(days=LIST_YEARS * 365.25)).timestamp() * 1000)
    rows = await io.all("SELECT p.pid, p.ratio, p.created, s.family, s.dynasty, s.best_ball FROM player_price p "
                        "JOIN trade t ON t.tid = p.tid JOIN league_season s ON s.lid = t.lid WHERE p.created >= ?", (cutoff,))
    groups = {}
    now_ms = now.timestamp() * 1000
    for r in rows:
        if r["best_ball"]:
            continue
        w = 0.5 ** ((now_ms - r["created"]) / 86400000 / market.HALF_LIFE_DAYS)
        groups.setdefault((r["family"], r["pid"]), []).append((r["ratio"], w))
        if r["dynasty"]:
            groups.setdefault(("all", r["pid"]), []).append((r["ratio"], w))
    asof = _iso(now)
    # Upsert this run's rows, then drop the rest: a run that fails part way leaves yesterday's lists, never none.
    stmts = []
    for (fam, pid), pairs in groups.items():
        stmts.append(("INSERT INTO market_list (family, pid, ratio, n, asof) VALUES (?, ?, ?, ?, ?) ON CONFLICT (family, pid) "
                      "DO UPDATE SET ratio = excluded.ratio, n = excluded.n, asof = excluded.asof",
                      (fam, pid, round(market.weighted_median(pairs), 4), len(pairs), asof)))
    stmts.append(("DELETE FROM market_list WHERE asof != ?", (asof,)))
    stmts.append(_kv_put("lists_at", asof, now))
    await io.run(stmts)


async def crawl(io, seeds, now, discover_due):
    """Every phase in order, for hosts that run them in one go (the backfill). The Workflow runs them as steps."""
    out = {"seasons_new": 0}
    await refresh(io, now)
    if discover_due:
        for seed in seeds:
            for scope in ("format", "all"):
                out["seasons_new"] += (await discover(io, seed, scope, now))["seasons_new"]
        await mark_discovered(io, now)
    await reprice_now(io, now)
    await compute_lists(io, now)
    return out
