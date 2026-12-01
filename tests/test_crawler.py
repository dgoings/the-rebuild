import asyncio
import datetime as dt
import json
import sqlite3
import unittest

from rebuild import crawler, market_store as ms
from tests import market_fixture as mf

NOW = dt.datetime(2026, 11, 20, 12, tzinfo=mf.UTC)
D1_MAX_PARAMS = 100


class FakeIO:
    """The crawler's I/O over fixture texts and an in-memory sqlite3 database built from the migration."""

    def __init__(self, texts):
        self.texts = texts
        self.asked = []
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        with open(ms.SCHEMA_PATH) as f:
            self.conn.executescript(f.read())

    async def get(self, key):
        self.asked.append(key)
        return self.texts.get(key)

    @staticmethod
    def _d1(params):
        if len(params) > D1_MAX_PARAMS:   # D1 refuses what sqlite3 would allow
            raise sqlite3.OperationalError("too many SQL variables")

    async def all(self, sql, params=()):
        self._d1(params)
        return [dict(r) for r in self.conn.execute(sql, tuple(params))]

    async def run(self, stmts):
        for sql, params in stmts:
            self._d1(params)
            self.conn.execute(sql, tuple(params))
        self.conn.commit()

    def rows(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(sql, params)]


class FailingIO(FakeIO):
    """Runs statements one by one, each committed (as D1's batches are), and fails after `ok` of them."""

    def __init__(self, texts, ok):
        super().__init__(texts)
        self.ok = ok

    async def run(self, stmts):
        for sql, params in stmts:
            if self.ok <= 0:
                raise RuntimeError("D1 went away")
            self.ok -= 1
            self.conn.execute(sql, tuple(params))
            self.conn.commit()


def texts():
    t = mf.world()
    t["players"] = json.dumps(mf.pdb(mf.WORLD_PLAYERS))
    t["snapshot_index"] = json.dumps([["2024-01-01T00:00:00Z", "5a000"], [(NOW - dt.timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%SZ"), "5a001"]])
    t["snapshot/5a000"] = mf.values_csv({"Player Bix|RB": 5000, "Player Cod|WR": 4000})
    t["snapshot/5a001"] = t["snapshot/5a000"]
    t["values_csv"] = mf.values_csv({"Player Bix|RB": 6000, "Player Cod|WR": 3000}, picks={"2027 Mid 1st": 4500, "2028 Mid 1st": 4200})
    return t


def run(coro):
    return asyncio.run(coro)


def discovered():
    io = FakeIO(texts())
    run(crawler.discover(io, "L1", "format", NOW))
    run(crawler.discover(io, "L1", "all", NOW))
    return io


class DiscoverTest(unittest.TestCase):
    def test_discover_stores_format_and_all_pools(self):
        io = discovered()
        lids = {r["lid"] for r in io.rows("SELECT lid FROM league_season")}
        self.assertEqual(lids, {"L1", "L0", "L2", "L3", "L5", "L5p"})
        self.assertEqual(len(io.rows("SELECT * FROM trade")), 5)
        self.assertEqual(len(io.rows("SELECT * FROM player_price")), 10)
        self.assertEqual({r["priced"] for r in io.rows("SELECT priced FROM trade")}, {1})
        pool = json.loads(io.rows("SELECT v FROM kv WHERE k = 'pool/L1/format'")[0]["v"])
        self.assertEqual(pool["lids"], ["L2", "L5"])

    def test_discover_reuses_pool_within_7_days(self):
        io = discovered()
        io.asked.clear()
        run(crawler.discover(io, "L1", "format", NOW + dt.timedelta(days=2)))
        self.assertFalse([k for k in io.asked if k.startswith("user/") or "/transactions/" in k])
        io.asked.clear()
        run(crawler.discover(io, "L1", "format", NOW + dt.timedelta(days=8)))
        self.assertTrue([k for k in io.asked if k.startswith("user/")])
        self.assertFalse([k for k in io.asked if "/transactions/" in k])


class RefreshTest(unittest.TestCase):
    def test_refresh_reads_recent_weeks_only(self):
        io = discovered()
        io.asked.clear()
        run(crawler.refresh(io, NOW))
        weeks = sorted({k for k in io.asked if "/transactions/" in k})
        expect = sorted(f"league/{lid}/transactions/{w}" for lid in ("L1", "L2", "L3", "L5") for w in (1, 11, 12))
        self.assertEqual(weeks, expect)

    def test_refresh_keeps_trades_when_week_fails(self):
        io = discovered()
        t = io.texts
        lg = json.loads(t["league/L2"])
        lg["status"] = "complete"
        t["league/L2"] = json.dumps(lg)
        t.pop("league/L2/transactions/1")
        run(crawler.refresh(io, NOW))
        self.assertEqual(io.rows("SELECT status FROM league_season WHERE lid = 'L2'")[0]["status"], "in_season")
        self.assertEqual(len(io.rows("SELECT * FROM trade WHERE lid = 'L2'")), 1)

    def test_season_turning_complete_reads_all_weeks(self):
        io = discovered()
        lg = json.loads(io.texts["league/L2"])
        lg["status"] = "complete"
        io.texts["league/L2"] = json.dumps(lg)
        io.asked.clear()
        run(crawler.refresh(io, NOW))
        self.assertEqual(len([k for k in io.asked if k.startswith("league/L2/transactions/")]), 18)
        self.assertEqual(io.rows("SELECT status FROM league_season WHERE lid = 'L2'")[0]["status"], "complete")
        io.asked.clear()
        run(crawler.refresh(io, NOW))
        self.assertFalse([k for k in io.asked if k.startswith("league/L2")])

    def test_new_trade_is_stored_and_priced(self):
        io = discovered()
        new = mf.trade(NOW - dt.timedelta(days=1), {1: ["1002"], 2: ["1001"]}, tid="TNEW")
        io.texts["league/L2/transactions/12"] = json.dumps([new])
        run(crawler.refresh(io, NOW))
        self.assertEqual(io.rows("SELECT priced, week FROM trade WHERE tid = 'TNEW'"), [{"priced": 1, "week": 12}])


    def test_prices_more_trades_than_d1_binds_at_once(self):
        io = FakeIO(texts())
        trades = [mf.trade(NOW - dt.timedelta(days=2, minutes=k), {1: ["1001"], 2: ["1002"]}, tid=f"T{k:03d}") for k in range(150)]
        lg = mf.league("L9", 2026)
        rec = crawler.market.reduce_season(lg, [trades] + [[] for _ in range(17)])
        run(io.run(ms.statements_for_season(rec, lg, "L9", "x")))
        self.assertEqual(run(crawler.price_pending(io)), 150)

    def test_no_snapshot_index_prices_nothing(self):
        io = discovered()
        new = mf.trade(NOW - dt.timedelta(days=1), {1: ["1002"], 2: ["1001"]}, tid="TNEW")
        io.texts["league/L2/transactions/12"] = json.dumps([new])
        del io.texts["snapshot_index"]   # the site could not be read
        run(crawler.refresh(io, NOW))
        self.assertEqual(io.rows("SELECT priced FROM trade WHERE tid = 'TNEW'"), [{"priced": 0}])

    def test_discover_lets_go_of_texts_it_is_done_with(self):
        io = FakeIO(texts())
        out = run(crawler.discover(io, "L1", "format", NOW))
        self.assertGreater(out["seasons_new"], 0)
        self.assertLess(out["held"], out["calls"])


class NowAndListsTest(unittest.TestCase):
    def test_lists_survive_a_failed_rewrite(self):
        io = discovered()
        run(crawler.reprice_now(io, NOW))
        run(crawler.compute_lists(io, NOW))
        lists, picks = io.rows("SELECT * FROM market_list"), io.rows("SELECT * FROM pick_value")
        self.assertTrue(lists and picks)
        bad = FailingIO({}, ok=1)
        bad.conn = io.conn
        bad.texts = io.texts
        for phase in (crawler.reprice_now, crawler.compute_lists):
            bad.ok = 1
            with self.assertRaises(RuntimeError):
                run(phase(bad, NOW + dt.timedelta(days=1)))
        self.assertEqual(len(io.rows("SELECT * FROM market_list")), len(lists))
        self.assertEqual(len(io.rows("SELECT * FROM pick_value")), len(picks))

    def test_lists_rewrite_drops_players_no_longer_traded(self):
        io = discovered()
        run(crawler.compute_lists(io, NOW))
        run(io.run([("INSERT INTO market_list VALUES ('all', 'GONE', 2.0, 9, '2020-01-01T00:00:00Z')", ())]))
        run(crawler.compute_lists(io, NOW))
        self.assertEqual(io.rows("SELECT * FROM market_list WHERE pid = 'GONE'"), [])

    def test_reprice_now_writes_players_and_picks(self):
        io = discovered()
        run(crawler.reprice_now(io, NOW))
        got = {r["pid"]: (r["name"], r["pos"], r["sf"]) for r in io.rows("SELECT * FROM player")}
        self.assertEqual(got, {"1001": ("Player Bix", "RB", 6000), "1002": ("Player Cod", "WR", 3000)})
        picks = io.rows("SELECT * FROM pick_value WHERE season = 2027 AND round = 1 AND teams = 12 AND superflex = 1")
        self.assertEqual(picks[0]["value"], 4500)
        self.assertFalse(io.rows("SELECT * FROM pick_value WHERE season <= 2026"))

    def test_lists_weighted_median_and_families(self):
        io = FakeIO({})
        day = lambda d: mf.ms(NOW - dt.timedelta(days=d))  # noqa: E731
        stmts = []
        for lid, fam, bb in (("A", "12|sf|0.5|no|dyn", 0), ("B", "10|1qb|1|no|dyn", 0), ("C", "12|sf|0.5|no|dyn", 1)):
            stmts.append(("INSERT INTO league_season VALUES (?, 2026, 'in_season', NULL, 'A', ?, 1, ?, 1, 12, 'x', '')", (lid, fam, bb)))
        for k, (lid, ratio, days) in enumerate((("A", 1.5, 30), ("A", 1.4, 5), ("A", 0.5, 600), ("B", 0.9, 10), ("C", 3.0, 1), ("A", 9.9, 800))):
            stmts.append(("INSERT INTO trade VALUES (?, ?, 2026, 1, ?, 1)", (f"t{k}", lid, day(days))))
            stmts.append(("INSERT INTO player_price VALUES (?, '1001', ?, ?)", (f"t{k}", ratio, day(days))))
        run(io.run(stmts))
        run(crawler.compute_lists(io, NOW))
        got = {r["family"]: (r["ratio"], r["n"]) for r in io.rows("SELECT family, ratio, n FROM market_list WHERE pid = '1001'")}
        self.assertEqual(got, {"12|sf|0.5|no|dyn": (1.4, 3), "10|1qb|1|no|dyn": (0.9, 1), "all": (1.4, 4)})


class CrawlTest(unittest.TestCase):
    def test_url_for(self):
        self.assertEqual(crawler.url_for("league/L1", "https://site"), "https://api.sleeper.app/v1/league/L1")
        self.assertEqual(crawler.url_for("players", "https://site"), "https://site/data/players.json")
        self.assertEqual(crawler.url_for("snapshot_index", "https://site"), "https://site/data/snapshot_index.json")
        self.assertTrue(crawler.url_for("snapshot/abc", "x").endswith("/dynastyprocess/data/abc/files/values.csv"))

    def test_crawl_runs_every_phase(self):
        io = FakeIO(texts())
        out = run(crawler.crawl(io, ["L1"], NOW, discover_due=True))
        self.assertGreater(out["seasons_new"], 0)
        self.assertTrue(io.rows("SELECT * FROM market_list"))
        self.assertTrue(io.rows("SELECT * FROM player"))
        self.assertTrue(run(crawler.discovery_due(FakeIO({}), NOW)))


if __name__ == "__main__":
    unittest.main()
