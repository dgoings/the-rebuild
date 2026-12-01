import datetime as dt
import json
import sqlite3
import unittest

from rebuild import market, market_store as ms
from rebuild.league import fmt_of, same_family
from tests import market_fixture as mf

NOW = dt.datetime(2026, 11, 20, 12, tzinfo=mf.UTC)
PDB = mf.pdb({"1001": ("Player Bix", "RB"), "1002": ("Player Cod", "WR")})


def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    with open(ms.SCHEMA_PATH) as f:
        conn.executescript(f.read())
    return conn


def run(conn, stmts):
    for sql, params in stmts:
        conn.execute(sql, params)


def rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params)]


def store(conn, lid, trades, **kw):
    lg = mf.league(lid, 2026, **kw)
    rec = market.reduce_season(lg, [trades] + [[] for _ in range(17)])
    run(conn, ms.statements_for_season(rec, lg, lid, NOW.isoformat()))


def snaps(*dated):
    index, texts = [], {}
    for k, (when, values) in enumerate(dated):
        sha = f"5a{k:03d}"
        index.append([when.strftime("%Y-%m-%dT%H:%M:%SZ"), sha])
        texts[sha] = mf.values_csv(values, date=when.strftime("%Y-%m-%d"))
    return index, texts


def price(conn, index, texts):
    pairs = ms.unpriced(lambda sql, p=(): rows(conn, sql, p))
    run(conn, ms.price_statements(pairs, PDB, index, texts))


class StoreTest(unittest.TestCase):
    def test_price_batch_fits_d1(self):
        self.assertLessEqual(ms.PRICE_BATCH, 100)   # pieces_sql and sides_sql bind one tid each; D1 binds at most 100


    def test_family_key_matches_same_family(self):
        a, b, c = (fmt_of(mf.league("A", 2026)), fmt_of(mf.league("B", 2026)), fmt_of(mf.league("C", 2026, teams=10, superflex=False)))
        self.assertTrue(same_family(a, b))
        self.assertEqual(market.family_key(a), market.family_key(b))
        self.assertFalse(same_family(a, c))
        self.assertNotEqual(market.family_key(a), market.family_key(c))
        self.assertEqual(market.family_key(a), "12|sf|0.5|no|dyn")

    def test_season_upsert_is_idempotent(self):
        conn = db()
        t = mf.trade(NOW - dt.timedelta(days=3), {1: ["1001"], 2: ["1002"]}, tid="T1")
        store(conn, "L1", [t])
        store(conn, "L1", [t])
        self.assertEqual([len(rows(conn, f"SELECT * FROM {x}")) for x in ("league_season", "trade", "piece", "side")], [1, 1, 2, 2])
        ls = rows(conn, "SELECT * FROM league_season")[0]
        self.assertEqual((ls["family"], ls["label"], ls["root"]), ("12|sf|0.5|no|dyn", "12T SF 0.5PPR", "L1"))
        self.assertEqual(rows(conn, "SELECT week FROM trade")[0]["week"], 1)

    def test_upsert_never_deletes_trades(self):
        conn = db()
        store(conn, "L1", [mf.trade(NOW - dt.timedelta(days=3), {1: ["1001"], 2: ["1002"]}, tid="T1")])
        store(conn, "L1", [], status="in_season")
        self.assertEqual(len(rows(conn, "SELECT * FROM trade")), 1)
        self.assertEqual(rows(conn, "SELECT status FROM league_season")[0]["status"], "in_season")

    def test_prices_trade_like_pr9(self):
        conn = db()
        store(conn, "L1", [mf.trade(NOW - dt.timedelta(days=3), {1: ["1001"], 2: ["1002"]}, tid="T1")])
        index, texts = snaps((NOW - dt.timedelta(days=6), {"Player Bix|RB": 5000, "Player Cod|WR": 4000}))
        price(conn, index, texts)
        got = {r["pid"]: round(r["ratio"], 4) for r in rows(conn, "SELECT pid, ratio FROM player_price")}
        self.assertEqual(got, {"1001": 0.8, "1002": 1.25})
        vals = sorted(r["value_then"] for r in rows(conn, "SELECT value_then FROM piece"))
        self.assertEqual(vals, [4000, 5000])
        self.assertEqual(rows(conn, "SELECT priced FROM trade")[0]["priced"], 1)

    def test_unpriced_trade_is_retried(self):
        conn = db()
        store(conn, "L1", [mf.trade(NOW - dt.timedelta(days=3), {1: ["1001"], 2: ["1002"]}, tid="T1")])
        index, texts = snaps((NOW - dt.timedelta(days=6), {"Player Bix|RB": 5000, "Player Cod|WR": 4000}))
        price(conn, index, {})   # the week's snapshot could not be read
        self.assertEqual(rows(conn, "SELECT priced FROM trade")[0]["priced"], 0)
        self.assertEqual(rows(conn, "SELECT * FROM player_price"), [])
        self.assertEqual(ms.needed_shas(ms.unpriced(lambda sql, p=(): rows(conn, sql, p)), index), [index[0][1]])
        price(conn, index, texts)
        self.assertEqual(len(rows(conn, "SELECT * FROM player_price")), 2)

    def test_trade_past_a_stale_index_waits(self):
        conn = db()
        store(conn, "L1", [mf.trade(NOW - dt.timedelta(days=3), {1: ["1001"], 2: ["1002"]}, tid="T1")])
        old = (NOW - dt.timedelta(days=30), {"Player Bix|RB": 5000, "Player Cod|WR": 4000})
        index, texts = snaps(old)   # the index stopped a month ago: a newer week's values may be missing
        price(conn, index, texts)
        self.assertEqual(rows(conn, "SELECT priced FROM trade")[0]["priced"], 0)
        index, texts = snaps(old, (NOW - dt.timedelta(days=5), {"Player Bix|RB": 5000, "Player Cod|WR": 5000}))
        price(conn, index, texts)
        self.assertEqual({r["pid"]: r["ratio"] for r in rows(conn, "SELECT pid, ratio FROM player_price")}, {"1001": 1.0, "1002": 1.0})

    def test_empty_index_prices_nothing(self):
        conn = db()
        store(conn, "L1", [mf.trade(NOW - dt.timedelta(days=3), {1: ["1001"], 2: ["1002"]}, tid="T1")])
        price(conn, [], {})
        self.assertEqual(rows(conn, "SELECT priced FROM trade")[0]["priced"], 0)

    def test_trade_before_the_feed_is_done_unpriced(self):
        conn = db()
        store(conn, "L1", [mf.trade(NOW - dt.timedelta(days=300), {1: ["1001"], 2: ["1002"]}, tid="T1")])
        index, texts = snaps((NOW - dt.timedelta(days=30), {"Player Bix|RB": 5000}))
        price(conn, index, texts)
        self.assertEqual(rows(conn, "SELECT priced FROM trade")[0]["priced"], 1)
        self.assertEqual(rows(conn, "SELECT * FROM player_price"), [])

    def test_no_names_stored(self):
        conn = db()
        store(conn, "L1", [mf.trade(NOW - dt.timedelta(days=3), {1: ["1001"], 2: ["1002"]}, tid="T1")])
        dump = json.dumps([list(r) for r in conn.iterdump()])
        for leak in ("Secret", "Manager", "U1", "secret"):
            self.assertNotIn(leak, dump)


if __name__ == "__main__":
    unittest.main()
