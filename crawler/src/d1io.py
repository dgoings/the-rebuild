"""The crawler's I/O inside the Python Worker (rebuild/crawler.py's protocol): Workers fetch with pacing for Sleeper,
D1 for the database. The pure helpers (to_d1, batches, seeds) are tested in CPython (tests/test_d1io.py); the class
needs the Workers runtime (`js`, `workers`), imported only when it runs."""
import asyncio
import json
import time

USER_AGENT = "the-rebuild/1.0 (+https://github.com/Baby-in-the-bathwater/the-rebuild)"   # as rebuild/sleeper.py
PER_MINUTE = 300      # well under Sleeper's published 1,000 a minute
CONCURRENCY = 6
TRIES = 3
BATCH = 50            # statements per D1 batch (one transaction each)


def to_d1(value, null):
    """A Python value as D1 binds it: None becomes JavaScript null (Pyodide would pass undefined, which D1 rejects),
    booleans become 0/1."""
    if value is None:
        return null
    if isinstance(value, bool):
        return int(value)
    return value


def batches(stmts, size=BATCH):
    for k in range(0, len(stmts), size):
        yield stmts[k:k + size]


def seeds(text):
    """The SEEDS secret: comma-separated league ids."""
    return [s.strip() for s in str(text or "").split(",") if s.strip()]


class D1IO:
    def __init__(self, env, site):
        self.env, self.site = env, site.rstrip("/")
        self.sem = asyncio.Semaphore(CONCURRENCY)
        self.next_at = 0.0
        self.calls = 0

    async def get(self, key):
        from workers import fetch   # Workers runtime only
        from rebuild.crawler import url_for
        url = url_for(key, self.site)
        async with self.sem:
            now = time.monotonic()
            wait = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + 60.0 / PER_MINUTE
            if wait:
                await asyncio.sleep(wait)
            for attempt in range(TRIES):
                try:
                    r = await fetch(url, headers={"User-Agent": USER_AGENT})
                    self.calls += 1
                    if r.status == 404:
                        return None
                    if r.status == 200:
                        return await r.text()
                except Exception:   # a network error: try again
                    pass
                await asyncio.sleep(2 ** attempt * 2)
        return None

    def _stmt(self, sql, params):
        import js
        null = js.JSON.parse("null")
        return self.env.DB.prepare(sql).bind(*[to_d1(v, null) for v in params])

    async def all(self, sql, params=()):
        import js
        res = await self._stmt(sql, tuple(params)).all()
        return json.loads(js.JSON.stringify(res.results))

    async def run(self, stmts):
        from pyodide.ffi import to_js
        for chunk in batches(list(stmts)):
            await self.env.DB.batch(to_js([self._stmt(sql, tuple(p)) for sql, p in chunk]))
