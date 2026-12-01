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
    """trade_ratios: one trade priced at its week's values."""

    def ratios(self, t, rows=None, picks=None, superflex=True, **kw):
        rows = rows or {"Player Bix|RB": 4000, "Player Cod|WR": 4400}
        then = trade_history.snapshot_values(mf.values_csv(rows, superflex=superflex, picks=picks), superflex, "2026-08-12")
        s = season("L1", [t], superflex=superflex, **kw)
        return market.trade_ratios(s, s["trades"][0], PDB, then)

    def of(self, ratios, pid):
        return next(round(r, 2) for _, p, r in ratios if p == pid)

    def test_ratio_is_what_the_side_gave_over_what_it_got(self):
        values, ratios, skipped = self.ratios(mf.trade(ago(10), {1: ["1001"], 2: ["1002"]}))
        self.assertEqual((self.of(ratios, "1001"), self.of(ratios, "1002"), skipped), (1.1, 0.91, 0))
        self.assertEqual(sorted(values.values()), [4000, 4400])

    def test_haul_shares_one_ratio(self):
        rows = {"Player Bix|RB": 3000, "Player Dap|WR": 1000, "Player Cod|WR": 5000}
        _, ratios, _ = self.ratios(mf.trade(ago(10), {1: ["1001", "1003"], 2: ["1002"]}), rows)
        self.assertEqual((self.of(ratios, "1001"), self.of(ratios, "1003")), (1.25, 1.25))

    def test_skips_unpriceable_players(self):
        cheap = {"Player Bix|RB": 4000, "Player Cod|WR": 4400, "Player Dap|WR": 400}
        self.assertEqual(self.ratios(mf.trade(ago(10), {1: ["1003"], 2: ["1002"]}), cheap)[1:], ([("2", "1002", 400 / 4400)], 1))
        _, ratios, skipped = self.ratios(mf.trade(ago(10), {1: ["1001"], 2: ["1002"]}, faab=[(1, 2, 10)]))
        self.assertEqual(([p for _, p, _ in ratios], skipped), ([], 2))   # FAAB marks both sides of the deal
        self.assertEqual(self.ratios(mf.trade(ago(10), {1: ["1001"], 2: [(2027, 1, 1)]}))[1:], ([], 1))

    def test_no_snapshot_skips_the_trade(self):
        s = season("L1", [mf.trade(ago(10), {1: ["1001"], 2: ["1002"]})])
        self.assertEqual(market.trade_ratios(s, s["trades"][0], PDB, None), ({}, [], 2))

    def test_picks_are_priced_at_the_mid_slot(self):
        _, ratios, _ = self.ratios(mf.trade(ago(10), {1: ["1001"], 2: [(2027, 1, 2)]}), {"Player Bix|RB": 4000},
                                   picks={"2027 Mid 1st": 4800, "2027 1st": 4000})
        self.assertEqual(self.of(ratios, "1001"), 1.2)

    def test_three_team_gave_is_what_left_R(self):
        rows = {"Player Bix|RB": 4000, "Player Cod|WR": 2000, "Player Dap|WR": 3000, "Player Fem|TE": 9000}
        t = mf.trade(ago(10), {1: [("1001", 2)], 2: [("1002", 1), ("1004", 3)], 3: [("1003", 1)]})
        self.assertEqual(self.of(self.ratios(t, rows)[1], "1001"), round((2000 + 3000) / 4000, 2))

    def test_other_formats_use_their_own_column(self):
        _, ratios, _ = self.ratios(mf.trade(ago(10), {1: ["1001"], 2: ["1002"]}), superflex=False)
        self.assertEqual(self.of(ratios, "1001"), 1.1)

    def test_weighted_median_favors_heavy_weights(self):
        self.assertEqual(market.weighted_median([(1.5, 0.84), (1.4, 0.97), (0.5, 0.03), (0.6, 0.02)]), 1.4)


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
