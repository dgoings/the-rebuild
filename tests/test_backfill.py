import asyncio
import datetime as dt
import importlib.util
import os
import sqlite3
import unittest

from rebuild import crawler, market_store as ms
from tests import make_web_fixture
from tests.test_crawler import FakeIO, texts

ROOT = make_web_fixture.ROOT
spec = importlib.util.spec_from_file_location("backfill_market", os.path.join(ROOT, "web", "scripts", "backfill_market.py"))
backfill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backfill)

NOW = dt.datetime(2026, 11, 20, 12, tzinfo=dt.timezone.utc)
TABLES = ("league_season", "trade", "piece", "side", "player_price", "player", "pick_value", "market_list", "kv")


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


class BackfillTest(unittest.TestCase):
    def test_dump_inserts_round_trips(self):
        io = FakeIO(texts())
        asyncio.run(crawler.crawl(io, ["L1"], NOW, discover_due=True))
        lines = list(backfill.dump_inserts(io.conn))
        self.assertTrue(lines)
        self.assertTrue(all(x.startswith("INSERT INTO ") for x in lines))
        fresh = sqlite3.connect(":memory:")
        with open(ms.SCHEMA_PATH) as f:
            fresh.executescript(f.read())
        fresh.executescript("\n".join(lines))
        self.assertEqual(counts(fresh), counts(io.conn))
        self.assertGreater(counts(fresh)["player_price"], 0)

    def test_seeds_are_parsed_and_required(self):
        self.assertEqual(backfill.parse_seeds(" 1, 2 ,,3"), ["1", "2", "3"])
        with self.assertRaises(SystemExit):
            backfill.parse_seeds("")


if __name__ == "__main__":
    unittest.main()
