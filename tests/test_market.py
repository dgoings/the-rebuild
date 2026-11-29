import datetime as dt
import json
import unittest
from unittest import mock

from rebuild import market
from rebuild import trade_history
from rebuild.values import Values
from tests import market_fixture as mf

NOW = dt.datetime(2026, 11, 20, 12, tzinfo=mf.UTC)
PLAYERS = {"1001": ("Player Bix", "RB"), "1002": ("Player Cod", "WR"), "1003": ("Player Dap", "WR"),
           "1004": ("Player Fem", "TE"), "1005": ("Player Gul", "QB")}
PDB = mf.pdb(PLAYERS)


def ago(days):
    return NOW - dt.timedelta(days=days)


def index_and_snapshots(*snaps):
    """`snaps` are (date, {"Name|POS": value}, picks or None). Returns (index, {sha: csv})."""
    index, texts = [], {}
    for k, (date, rows, picks) in enumerate(snaps):
        sha = f"5a{k:03d}"
        index.append([date.strftime("%Y-%m-%dT%H:%M:%SZ"), sha])
        texts[sha] = mf.values_csv(rows, date=date.strftime("%Y-%m-%d"), picks=picks)
    return index, texts


def season(lid, trades, *, year=2026, **kw):
    return market.reduce_season(mf.league(lid, year, **kw), [trades] + [[] for _ in range(17)])


class ReduceTest(unittest.TestCase):
    def test_reduce_keeps_completed_trades_only_and_no_names(self):
        done = mf.trade(ago(5), {1: ["1001"], 2: ["1002"]})
        failed = mf.trade(ago(4), {1: ["1003"], 2: ["1004"]}, status="failed")
        waiver = {"type": "waiver", "status": "complete", "adds": {"1005": 1}, "created": mf.ms(ago(3))}
        rec = market.reduce_season(mf.league("L1", 2026), [[done, failed, waiver]] + [[] for _ in range(17)])
        self.assertEqual(len(rec["trades"]), 1)
        self.assertEqual(rec["fmt"]["label"], "12T SF 0.5PPR")
        self.assertEqual((rec["lid"], rec["season"], rec["status"]), ("L1", 2026, "complete"))
        text = json.dumps(rec)
        for leak in ("display_name", "metadata", "user_id", "owner_id", "Secret", "secret"):
            self.assertNotIn(leak, text)

    def test_labels(self):
        self.assertEqual(season("L1", [], teams=10, superflex=False, rec=1.0)["fmt"]["label"], "10T 1QB PPR")
        self.assertEqual(season("L1", [], rec=0.0, te_prem=0.5)["fmt"]["label"], "12T SF standard TEP")


class PriceTest(unittest.TestCase):
    def price(self, seasons, pid="1001", now_rows=None, snaps=None, own=(), years=2):
        index, texts = snaps or index_and_snapshots((ago(400), {"Player Bix|RB": 4000, "Player Cod|WR": 4400}, None))
        values_now = Values.from_csv(mf.values_csv(now_rows or {"Player Bix|RB": 5000}), True)
        return market.price_player(seasons, set(own), PDB, values_now, index, texts, pid, NOW, years)

    def test_ratio_is_what_the_side_gave_over_what_it_got(self):
        r = self.price([season("L1", [mf.trade(ago(10), {1: ["1001"], 2: ["1002"]})])])
        self.assertEqual(r["rows"][0]["ratio"], 1.1)
        self.assertEqual((r["dp_now"], r["fetch"], r["gap_pct"], r["n"]), (5000, 5500, 10, 1))
        self.assertEqual(r["rows"][0]["got"], ["Player Bix"])
        self.assertEqual(r["rows"][0]["gave"], ["Player Cod"])

    def test_haul_shares_one_ratio(self):
        snaps = index_and_snapshots((ago(400), {"Player Bix|RB": 3000, "Player Dap|WR": 1000, "Player Cod|WR": 5000}, None))
        r = self.price([season("L1", [mf.trade(ago(10), {1: ["1001", "1003"], 2: ["1002"]})])], snaps=snaps)
        self.assertEqual(r["rows"][0]["ratio"], 1.25)

    def test_weighted_median_favors_recent(self):
        rows = {"Player Bix|RB": 1000, "Player Cod|WR": 1500, "Player Dap|WR": 1400, "Player Fem|TE": 500, "Player Gul|QB": 600}
        snaps = index_and_snapshots((ago(900), rows, None))
        # weights 0.84 (1.5), 0.97 (1.4), 0.03 (0.5), 0.02 (0.6): the half-way weight falls on 1.4
        trades = [mf.trade(ago(30), {1: ["1001"], 2: ["1002"]}, tid="a"), mf.trade(ago(5), {1: ["1001"], 2: ["1003"]}, tid="b"),
                  mf.trade(ago(600), {1: ["1001"], 2: ["1004"]}, tid="c"), mf.trade(ago(700), {1: ["1001"], 2: ["1005"]}, tid="d")]
        r = self.price([season("L1", trades)], snaps=snaps, now_rows={"Player Bix|RB": 1000}, years=5)
        self.assertEqual(r["n"], 4)
        self.assertEqual(r["fetch"], 1400)
        old = next(x for x in r["rows"] if x["ratio"] == 0.5)
        self.assertAlmostEqual(old["weight"], 0.5 ** (600 / 120), places=3)
        self.assertEqual([x["date"] for x in r["rows"]], sorted((x["date"] for x in r["rows"]), reverse=True))

    def test_skips_unpriceable_trades(self):
        snaps = index_and_snapshots((ago(100), {"Player Bix|RB": 4000, "Player Cod|WR": 4400, "Player Dap|WR": 400}, None))
        trades = [mf.trade(ago(200), {1: ["1001"], 2: ["1002"]}, tid="before-feed"),
                  mf.trade(ago(50), {1: ["1001"], 2: [(2027, 1, 1)]}, tid="pick-no-rows"),
                  mf.trade(ago(40), {1: ["1001"], 2: ["1002"]}, faab=[(1, 2, 10)], tid="faab"),
                  mf.trade(ago(30), {1: ["1003"], 2: ["1002"]}, tid="cheap")]
        self.assertEqual(self.price([season("L1", trades)], snaps=snaps)["skipped"], 3)
        r = self.price([season("L1", trades)], pid="1003", snaps=snaps)
        self.assertEqual((r["n"], r["skipped"]), (0, 1))

    def test_picks_are_priced_at_the_mid_slot(self):
        snaps = index_and_snapshots((ago(100), {"Player Bix|RB": 4000}, {"2027 Mid 1st": 4800, "2027 1st": 4000}))
        r = self.price([season("L1", [mf.trade(ago(10), {1: ["1001"], 2: [(2027, 1, 2)]})])], snaps=snaps)
        self.assertEqual(r["rows"][0]["ratio"], 1.2)
        self.assertEqual(r["rows"][0]["gave"], ["2027 R1"])

    def test_years_window(self):
        trades = [mf.trade(ago(500), {1: ["1001"], 2: ["1002"]}, tid="a"), mf.trade(ago(900), {1: ["1001"], 2: ["1002"]}, tid="b")]
        snaps = index_and_snapshots((ago(1000), {"Player Bix|RB": 4000, "Player Cod|WR": 4400}, None))
        self.assertEqual(self.price([season("L1", trades, year=2024)], snaps=snaps)["n"], 1)
        self.assertEqual(self.price([season("L1", trades, year=2024)], snaps=snaps, years=5)["n"], 2)

    def test_three_team_gave_is_what_left_R(self):
        rows = {"Player Bix|RB": 4000, "Player Cod|WR": 2000, "Player Dap|WR": 3000, "Player Fem|TE": 9000}
        snaps = index_and_snapshots((ago(100), rows, None))
        t = mf.trade(ago(10), {1: [("1001", 2)], 2: [("1002", 1), ("1004", 3)], 3: [("1003", 1)]})
        r = self.price([season("L1", [t])], snaps=snaps)
        self.assertEqual(r["rows"][0]["ratio"], round((2000 + 3000) / 4000, 2))

    def test_own_league_rows_say_your_league(self):
        s = season("L1", [mf.trade(ago(10), {1: ["1001"], 2: ["1002"]})])
        self.assertEqual(self.price([s], own=["L1"])["rows"][0]["where"], "your league")
        self.assertEqual(self.price([s])["rows"][0]["where"], "12T SF 0.5PPR")

    def test_other_formats_use_their_own_column(self):
        rows = {"Player Bix|RB": 4000, "Player Cod|WR": 4400}
        index, texts = index_and_snapshots((ago(100), rows, None))
        sha = index[0][1]
        texts[sha] = mf.values_csv(rows, superflex=False, date="2026-08-12")   # 2QB column all 1s
        r = self.price([season("L1", [mf.trade(ago(10), {1: ["1001"], 2: ["1002"]})], superflex=False)], snaps=(index, texts))
        self.assertEqual(r["rows"][0]["ratio"], 1.1)

    def test_no_trades(self):
        r = self.price([season("L1", [])])
        self.assertEqual((r["n"], r["few"], r["fetch"], r["gap_pct"], r["rows"]), (0, True, None, None, []))
        self.assertEqual((r["name"], r["pos"]), ("Player Bix", "RB"))

    def test_few_flag(self):
        mk = lambda k: [mf.trade(ago(10 + i), {1: ["1001"], 2: ["1002"]}, tid=str(i)) for i in range(k)]  # noqa: E731
        self.assertTrue(self.price([season("L1", mk(4))])["few"])
        self.assertFalse(self.price([season("L1", mk(5))])["few"])

    def test_needed_snapshot_shas(self):
        index, _ = index_and_snapshots((ago(300), {}, None), (ago(100), {}, None), (ago(5), {}, None))
        s = season("L1", [mf.trade(ago(50), {1: ["1001"], 2: ["1002"]}), mf.trade(ago(60), {1: ["1003"], 2: ["1002"]})])
        self.assertEqual(market.needed_snapshot_shas([s], index, "1001", NOW, 2), [index[1][1]])


class ScanTest(unittest.TestCase):
    def scan(self, scope="format", years=2, texts=None):
        texts = mf.world() if texts is None else texts
        return mf.resolve(texts, lambda lookup: market.scan_step(lookup, "L1", scope, years, mf.WORLD_SEASON))

    def test_scan_runs_to_done(self):
        steps, asked, answered, last = self.scan()
        self.assertLess(steps, 12)
        self.assertEqual(json.loads(answered["market/pool/format"])["lids"], ["L2", "L5"])
        seasons = json.loads(answered["market/seasons/format"])
        self.assertEqual(sorted(seasons["lids"]), ["L0", "L1", "L2", "L5", "L5p"])
        self.assertEqual(sorted(seasons["own"]), ["L0", "L1"])
        self.assertTrue(seasons["complete"])
        for lid in ("L0", "L1", "L2", "L5p"):
            self.assertEqual(len(json.loads(answered[f"market/season/{lid}"])["trades"]), 1, lid)
        self.assertEqual(json.loads(answered["market/season/L5"])["trades"], [])
        self.assertEqual(last["progress"]["seasons_done"], last["progress"]["seasons_total"])
        self.assertEqual((last["progress"]["found"], last["progress"]["target"]), (2, 150))

    def test_all_scope_skips_the_format_family(self):
        _, _, answered, _ = self.scan(scope="all")
        self.assertEqual(json.loads(answered["market/pool/all"])["lids"], ["L3"])

    def test_pre_draft_leagues_walk_back(self):
        _, asked, answered, _ = self.scan()
        self.assertIn("league/L5p", asked)
        self.assertIn("market/season/L5p", answered)

    def test_years_window_stops_the_walk(self):
        _, asked, _, _ = self.scan(years=0)
        self.assertNotIn("league/L5p/transactions/1", asked)
        self.assertNotIn("league/L0/transactions/1", asked)

    def test_target_caps_the_pool(self):
        with mock.patch.object(market, "TARGET_LEAGUES", 1):
            _, _, answered, _ = self.scan()
        self.assertEqual(json.loads(answered["market/pool/format"])["lids"], ["L2"])

    def test_absent_keys_are_not_asked_again(self):
        texts = {k: v for k, v in mf.world().items() if "/transactions/" not in k}
        _, asked, answered, _ = self.scan(texts=texts)
        self.assertEqual(len(asked), len(set(asked)))
        self.assertEqual(json.loads(answered["market/season/L2"])["trades"], [])

    def test_discovery_has_a_budget(self):
        with mock.patch.object(market, "MAX_DISCOVERY_USERS", 2):
            _, asked, answered, _ = self.scan()
        self.assertNotIn(f"user/U3/leagues/nfl/{mf.WORLD_SEASON}", asked)
        self.assertEqual(json.loads(answered["market/pool/format"])["lids"], ["L2", "L5"])

    def test_cached_pool_skips_discovery(self):
        texts = mf.world()
        texts["market/pool/format"] = json.dumps({"lids": ["L2"], "built": "2026-11-20"})
        _, asked, _, _ = self.scan(texts=texts)
        self.assertFalse([k for k in asked if k.startswith("user/")])

    def test_batches_are_capped(self):
        with mock.patch.object(market, "MAX_KEYS", 5):
            out = market.scan_step(lambda k: None, "L1", "format", 2, mf.WORLD_SEASON)
            self.assertLessEqual(len(out["missing"]), 5)
            steps, asked, _, _ = self.scan()
        self.assertEqual(len(asked), len(set(asked)))

    def test_unknown_league_is_done_with_nothing(self):
        steps, _, _, last = mf.resolve({}, lambda lookup: market.scan_step(lookup, "L9", "format", 2, mf.WORLD_SEASON))
        self.assertTrue(last["done"])
        self.assertEqual(last["progress"]["found"], 0)


class PlayerValueTest(unittest.TestCase):
    def test_tries_each_listed_position(self):
        pdb = {"9": {"full_name": "Player Hun", "position": "CB", "fantasy_positions": ["CB", "WR"]}}
        v = Values.from_csv(mf.values_csv({"Player Hun|WR": 3100}), True)
        self.assertEqual(trade_history.player_value(v, pdb, "9"), 3100)
        self.assertEqual(trade_history.player_value(v, pdb, "missing"), 0)


if __name__ == "__main__":
    unittest.main()
