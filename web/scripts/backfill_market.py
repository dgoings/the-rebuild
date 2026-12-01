"""One-time backfill of the shared trade market, run from a laptop. Crawls Sleeper from the seed leagues the same way
the daily Cloudflare Workflow does (rebuild/crawler.py, 5 years back), into a local sqlite database, then writes the
rows as INSERT statements for D1:

    python3 web/scripts/backfill_market.py --seeds <league id,...> --site https://<the site>
    cd web && npx wrangler d1 execute <database> --remote --file ../out/market.sql

--site is where the trimmed player table and the snapshot index are read (/data/players.json, /data/snapshot_index.json).
Output goes to out/ (git-ignored): never commit it, it holds league ids. Rerunning resumes from the local database.
Standard library only."""
import argparse
import asyncio
import datetime as dt
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from rebuild import crawler, market_store as ms  # noqa: E402

USER_AGENT = "the-rebuild/1.0 (+https://github.com/Baby-in-the-bathwater/the-rebuild)"   # as rebuild/sleeper.py
PER_MINUTE = 900
CONCURRENCY = 8
TRIES = 3
TABLES = ("league_season", "trade", "side", "piece", "player_price", "player", "pick_value", "market_list", "kv")


def parse_seeds(text):
    seeds = [s.strip() for s in (text or "").split(",") if s.strip()]
    if not seeds:
        raise SystemExit("--seeds needs at least one league id")
    return seeds


def dump_inserts(conn):
    """Every row of the market tables as an INSERT statement, table by table."""
    for table in TABLES:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        for row in conn.execute(f"SELECT {', '.join(cols)} FROM {table}"):
            vals = ", ".join(_literal(v) for v in row)
            yield f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({vals});"


def _literal(v):
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


class LocalIO:
    """The crawler's I/O on a laptop: urllib with pacing and retries, sqlite3 for the database."""

    def __init__(self, conn, site):
        self.conn, self.site = conn, site.rstrip("/")
        self.sem = asyncio.Semaphore(CONCURRENCY)
        self.next_at = 0.0
        self.calls = 0
        self.cache = {}   # big static texts read more than once

    async def get(self, key):
        if key in self.cache:
            return self.cache[key]
        async with self.sem:
            now = time.monotonic()
            wait = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + 60.0 / PER_MINUTE
            if wait:
                await asyncio.sleep(wait)
            text = await asyncio.to_thread(self._fetch, crawler.url_for(key, self.site))
        self.calls += 1
        if self.calls % 500 == 0:
            print(f"  {self.calls} requests", flush=True)
        if key in ("players", "snapshot_index", "values_csv", "state/nfl"):
            self.cache[key] = text
        return text

    @staticmethod
    def _fetch(url):
        for attempt in range(TRIES):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                time.sleep(2 ** attempt * (5 if e.code == 429 else 1))
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                time.sleep(2 ** attempt)
        return None

    async def all(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(sql, tuple(params))]

    async def run(self, stmts):
        for sql, params in stmts:
            self.conn.execute(sql, tuple(params))
        self.conn.commit()


def open_db(path):
    fresh = not os.path.exists(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    if fresh:
        with open(ms.SCHEMA_PATH) as f:
            conn.executescript(f.read())
    return conn


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seeds", required=True, help="comma-separated league ids to start from")
    ap.add_argument("--site", required=True, help="the site's origin, for /data/players.json and /data/snapshot_index.json")
    ap.add_argument("--db", default=os.path.join(ROOT, "out", "market.sqlite"))
    ap.add_argument("--sql", default=os.path.join(ROOT, "out", "market.sql"))
    a = ap.parse_args(argv)
    seeds = parse_seeds(a.seeds)
    os.makedirs(os.path.dirname(a.db), exist_ok=True)
    conn = open_db(a.db)
    io = LocalIO(conn, a.site)
    now = dt.datetime.now(dt.timezone.utc)
    print(f"crawling from {len(seeds)} seed league(s)", flush=True)
    out = asyncio.run(crawler.crawl(io, seeds, now, discover_due=True))
    with open(a.sql, "w", encoding="utf-8") as f:
        for line in dump_inserts(conn):
            f.write(line + "\n")
    n = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("league_season", "trade", "player_price")}
    print(f"done: {io.calls} requests, {out['seasons_new']} new seasons; {n['league_season']} seasons, {n['trade']} trades, "
          f"{n['player_price']} priced player moves. SQL: {a.sql}")


if __name__ == "__main__":
    main()
