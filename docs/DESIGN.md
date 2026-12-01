# Design notes

## Planning options for how to run it

Three shapes were on the table. The repo ships the first two; the third is a path, not code.

| Option | Pros | Cons | Decision |
|-|-|-|-|
| **A. Local Python CLI** (`python -m rebuild`) | runs anywhere, full control, caches crawls on disk, no hosting | needs Python installed | shipped; the core |
| **B. GitHub Action** (workflow_dispatch) | zero install, inputs typed into a form, outputs as a downloadable artifact | 60-minute job cap, a fresh pool crawl is slow in CI, no persistent cache between runs | shipped as a wrapper around A; uses the shipped benchmark by default |
| **C. Hosted web app** (Streamlit / small Flask) | nicest UX, shareable link | hosting, uptime, rate limits against Sleeper from one IP, more code to maintain | not built; A + B cover the use |
| **D. Notebook (Colab)** | one click, visible intermediate tables | brittle to API shape, hard to version | not built |

A fifth path is the one this grew out of: run the CLI, then let a Claude session read `brief.md` and `board-data.json` to write the human brief and publish the board as a private artifact.

## Pipeline

```
league id + team
   |
   v
fetch.league_pull -> settings, rosters, users, traded picks, weekly matchups, trades, bracket
Values.from_csv -> DynastyProcess CSV (value_2qb if Superflex else value_1qb)
walk_lineage -> previous_league_id chain, one bundle per season (cached forever once complete)
benchmark    -> shipped JSON for the format family, or discover_pool + crawl_lineages + build
grade        -> team_rows (own league) -> z within league -> percentile on the pool -> the call
classify_assets -> sell / hold / keep
deals        -> counterparties -> tradeable items -> Ask / Target / Floor packages (sells) and Open / Target / Ceiling packages (buys)
board.render + report.write
```

## Metrics (per team-season)

All from weekly `matchups` (starters and `players_points`):

- `ppg`, `QB`, `RB`, `WR`, `TE`, `DEF`: points per week in total and by the position of the player in each starting slot.
- `eff`: actual starter points over the best possible lineup for the roster positions (Superflex slots take a QB when one is left and it beats the next flex option).
- `sf_qb_rate`: share of weeks a QB sat in the Superflex slot.
- `floor`, `above_med`: worst week; share of weeks above the league median that week.
- `depth` and `depQB/RB/WR/TE`: players on the final roster averaging a startable score (QB 14, RB 9, WR 9, TE 7 per game).
- `starter_age`: mean age on September 1 of the season across every start.
- `champ`, `playoff`: from `winners_bracket` (`p == 1` row's `w` is the champion).

Everything is z-scored within its league-season before pooling, so a 2019 league and a 2026 league are comparable and scoring quirks wash out.

## Benchmark tables

- **Coefficients by season**: OLS of win% z on the five positional z's. The sign and ordering across seasons is the stability check.
- **Champion profile**: mean z of each metric for champions, playoff teams, non-playoff teams; which position carried each champion.
- **Depth, Superflex-usage and age buckets**: win%, playoff rate, title rate.
- **Trajectories**: bottom-3 teams in every completed season with a following season, tracked for N+1..N+3 by roster id (roster ids persist across renewals; owner ids do not, which is how orphan takeovers are detected). Behaviour is classified from late-N (week 8+) and N+1 trades: net +1 first or +2 picks = sold for picks; the reverse = bought; trades without net picks = churned; none = stood pat. A pre-season variant uses only trades before N+1 week 1 (Sleeper files offseason trades under week 1), so every outcome column is a real forecast.
- **Pick hit rates**: rookie drafts (70%+ of picks are players with zero prior experience) by slot bucket (early / mid / late first by thirds, round 2, round 3) and position; bars are startable, top-24 and top-12 at the position by pooled ppg within three seasons.
- **Quantiles**: 101-point ladders of each metric's z across the pool, used for percentiles in the grade.

## The call

Inputs: rank in the league, startable-depth percentile on the pool, total-value rank (players + picks), core age (mean age of the top-8 assets by value).

- **contend**: top 40% by record and depth at or above the pool median.
- **rebuild**: bottom 35% by record, or thin depth (35th percentile or lower) on a bottom-half asset base, or a retool roster whose core age is 27+.
- **retool**: everything else.

Window: contend = this season; retool = next; rebuild = two seasons out if the core is under 25.5 and a first in the next draft is held, otherwise three.

## Ledger

Sell age by position (where the format's value curve turns down): QB 30, RB 25, WR 27, TE 28. In rebuild mode a player with value 900+ at or past that age (RB one year earlier) is a sell; one tier younger but already producing is also a sell (peak price). Value 600+ and clearly younger is a hold; 24 and under or a rookie is a keep.

## Packages

A counterparty's tradeable items are everything they hold worth 150+, each scored by what the asking side wants: in rebuild and retool mode firsts in the next two drafts score highest (projected early firsts higher still), then any first, players 25 and under, seconds. The builder searches every combination of up to four pieces from the sixteen most preferred items, keeps the ones that clear the target (3% slack under it) and picks the lowest cost: overshoot, plus twice any undershoot, minus a preference bonus for each piece worth at least a tenth of the target, plus a small per-piece penalty. It stops at two pieces when a two-piece answer exists. Nothing clears the target: the most valuable pieces go in.

Sell deals (rebuild, retool): Ask = 115%, Target = 100%, Floor = 88% of the outgoing asset; a deal is dropped when even the Floor package cannot reach 97% of the floor. The walk-away line names the most preferred piece in the target package.

Buy deals (contend, retool): the two weakest positions by this season's z, skipping any the roster already covers when healthy (two startable QBs in Superflex, two RBs, three WRs, one TE), so a weakness caused by missed games is not bought twice. Contend targets startable producers near or past the sell age on bottom-half teams and pays with picks and youth. Retool targets startable players young enough to be there when the window opens (value 1,500+, age at most one year under the position's sell age) on any team, surplus-heavy and pick-hungry teams first, and pays with picks other than the own first in the next draft plus youth outside the top-8 core. Variants read Open = 88%, Target = 100%, Ceiling = 115% of the incoming player; the walk-away line is the ceiling.

Deals are ordered by the size of the asset, then by the quality of the return (preference per piece, need fit, firsts in the next two drafts), and capped at four per asset; every player on the sell list gets its deals (no per-counterparty cap).

## Trade board

One HTML file whose layout follows the number of teams. With two rosters on screen it is three columns: your roster, then the deals with the selected team, their variants and the current trade, then theirs. A third roster (pinned with a tab's + button, or a third team in the trade) reflows it to a deal strip on top and the rosters side by side below in a horizontal scroller: yours with SELL / HOLD tags, the selected team, any pinned, and every team in the trade in progress. Once a trade involves three or more teams, the deal list steps aside and the trade takes the strip's full width, one block per team with what it gets, what it sends and its return; clearing the trade brings the list back. A tab per team (teams with drafted deals first) selects the team whose deals show. Originally the deal rail sat between two rosters with Ask / Target / Floor (or Open / Target / Ceiling for a buy) variants that highlight what you send (red) and receive (green) on both rosters and show the value return. Dark-first with a light palette for light-mode viewers. State (selected team, deal, variant, view, filters, custom trade) lives in `localStorage` only.

Clicking any player row or pick chip forks the shown deal into a custom trade (your roster feeds the send side, the counterparty's the receive side); the variant buttons go inactive and reset to the drafted deal. Team names carry the manager's Sleeper username, since DMs go by username.

**Injured sell assets** (v1.3.0, `trades.out_now`): a player whose Sleeper injury status is IR, PUP, Sus or DNR is out now (Out, Doubtful and Questionable are week to week and do not count; Sleeper gives no return date, so the tool does not guess one). While in-season trades are open (in season, at or before the league's trade deadline), an out-now sell asset is offered only to teams graded retool (`trades.retool_buyers`, any rank), as buyer A in three-team deals too, and the brief says so next to the sell list, with the other path: hold him and sell after the season to next year's contenders. Wherever the tool favors producers for a contender, an out-now player is not one: a contending third team never takes him, the contender bonus skips him, a contend-mode buy never targets him, and a contending user's packages mark him down. Healthy players' two-team deals are unchanged.

**Three-team deals** (`trades.three_team_deals`, rebuild and retool only): for each sell asset S and each buyer A (the same contenders the two-team deals use), you take one or two of A's most-wanted pieces X (leaving at least 15% of S), a third team B pays the rest Y (up to two pieces, from what a rebuilder wants), and B takes from A players a rebuilder does not want, Z (up to three, scored by B's two weakest positions, a contender's taste for startable players, and A's redundancy at S's position). Kept when X+Y is 97-120% of S, B's return Z/Y and A's return S/(X+Z) are both 87-115%, B is contending or Z fills one of its holes, Z suits B's grade (v1.2.1, `trades.bridge_fits` on `grade.team_types`: B never takes a player its own sell list would hold under the same rule as yours (`trades.ledger_sells`: rebuild sells at the turn, a year early for RBs, and two years early once he is producing; retool sells a year past the turn), and nobody past the turn unless B is retooling and he fills one of its two weakest spots; a contender takes anyone. A retooling B also pays the way your retool buys do (`trades.retool_spendable`): never its own first in the next draft or one of its eight most valuable players; B's contender bonus also follows its grade, with standings as the fallback when a team is ungraded), and the quality of your return (the two-team scoring) beats A's best two-team package by 0.10 (a bonus when Z fills B's hole ranks the deals that clear that bar but does not count toward it). Two per sell asset (different buyers), eight in all. On the board a custom trade is a list of moves (piece, from, to); clicking your roster sends to the selected team, clicking any other roster sends to you, any piece can be dragged onto another team's block or roster to send it there instead, and the trade survives selecting other teams; pin more rosters to pull pieces from any number of teams. Each team's return shows once a third team is in.

**All deals** lists every drafted deal as a card with its variants side by side, in the brief's ranked order, sortable by return, value or team and filterable by the asset.

**P/V (production vs price)**: among rostered players at a position with 4+ games with points, a player's rank by points per game against his rank by value; the gap shows on every row. Tags split on the sell age: BUY LOW is a startable player under it producing at least twice as well as priced (and 6+ spots better); SELL HIGH is a player at or past it, worth 900+, not on IR, priced at least twice as well as producing. Old players producing cheaply and young players priced on their future show in the gap but are not tagged.

**League trades** (`trade_history.py`): every completed trade across the league's seasons, each side priced with the DynastyProcess snapshot committed the week of the trade (the data repo commits `values.csv` weekly; snapshots are immutable and cached under `cache/dp_history/`) and with today's values. Picks then: the exact slot when that draft was next, the Mid tier the season after, flat or discounted beyond. Picks now: the value today of the player drafted with it (the original owner comes from the draft order; Sleeper's pick `roster_id` is the picker), or the board's pick price if undrafted. A side wins when it is ahead by 10% of the larger side and 150+ value; otherwise even. Starter points: points the received players (or drafted players) scored in that roster's starting lineup from the trade week on. Managers are keyed by Sleeper user id. The market table credits each two-team side's return (received / sent, at trade time) to what it sent, by value share, and averages by category; 108%+ reads as a premium, 92% or under as below market, under 5 trades as thin. Consolidation is the return to the side that sold the single best asset for more pieces. FAAB is shown, not valued. The feed begins in February 2019 (its early files use older column and pick names, which are mapped): a trade older than that is shown but not priced at the time. The brief lists the first twelve deals; the board shows all of them.

**Custom league weights** (off by default; everything above is pure DP when off). A toggle above the board, one row, on the Trade board view only:

- **Steepness.** DP's values are almost exactly `10,467 × e^(−0.0235 × rank)` (fitted across 620 players), so any value moves to another steepness from the value alone: `new = 10,467 × (dp / 10,467) ^ (steepness / 0.0235)`, which covers picks and their discounts too. The default is 0.015, tuned so far on a single 12-team Superflex league: re-pricing 48 of its 54 trades with the values of their week, the median gap between the two sides is 53% at DP's 0.0235 and 32% at 0.015, flat below that. A flatter curve pulls any two sides closer together, so this overstates the case somewhat; it is a constant, not refit each run, and other leagues may fit differently.
- **Lineup cost.** For each team in a trade, the board builds its best lineup from season points per game and the league's roster slots (narrowest slots first; IR and taxi players sit out, and stay out after a trade), before and after the trade, and multiplies the change in weekly points by a rate for the team's type: contend 300, retool 150, rebuild 50 per point. Those rates are placeholders with no evidence behind them yet. A team's return is `max(0, value received + lineup amount) / value sent`.
- **Team types** come from running the grade on every team (a team that cannot be graded is retool). Each roster header has a dropdown to override one; overrides are kept until set back to the app's grade, and Reset does not clear them.
- Roster values show the DP value beneath ("was"), the trade panel shows each team's lineup line and your pure DP return, and All deals re-prices its returns with a note naming the settings. The deal list is not rebuilt: drafted deals and their ranked order still come from DP values, and "Walk away if" numbers are marked as DP. P/V tags, League trades, `brief.md` and `summary.json` stay on DP.
- The trade board template is split into shared sources in `rebuild/templates/`: `board.css`, `board_body.html`, `board.js` (reads its data from `window.__BOARD_DATA__`) and `board_weights.js`, with `trade_board.html` as the shell. `board.render` inlines them into one self-contained file; the website loads the same four files.
- The weights logic lives in `rebuild/templates/board_weights.js`, inlined into the board at render time and tested with `node --test tests/board_weights.test.js` (newer Node versions do not accept a bare folder) and `py -3 -m unittest discover tests`.

## Shared trade market

The hosted site's *League trades* wider scopes and *Player market* view read one shared store of trades across Sleeper leagues, crawled once on Cloudflare instead of in each browser. The CLI board has neither.

**Crawl.** `rebuild/crawler.py`, one async core with three hosts: CPython tests, the one-time laptop backfill (`web/scripts/backfill_market.py`, 5 years back), and the daily Cloudflare Workflow (`crawler/src/entry.py`, a Python Worker on a cron). It starts from a few seed leagues (the `SEEDS` secret, never in the repo) and discovers like `market.scan_step`: level by level from a seed's managers' leagues until 150 leagues are found, scope *format* keeping NFL leagues in the seed's format family (`league.same_family`) and scope *all* dynasty leagues of every other format, each followed back through `previous_league_id`. A discovery pool is reused for 7 days. Each day the Workflow re-reads every league-season not yet complete (its league object and transaction weeks 1, the previous and the current; a season that turned complete is read in full once, then frozen; a week that cannot be read leaves the stored trades alone), prices new trades, writes today's values and recomputes the lists. Sleeper pacing: 300 requests a minute on Cloudflare, 900 from a laptop.

**Store.** D1 (`web/migrations/0001_market.sql`, staging and production each their own database). League-seasons with their format family key (`market.family_key`) and label; completed trades (Sleeper's transaction id) with every received piece and who sent it; no names or user ids. Completed trades are never changed or deleted.

**Price.** Each trade is priced once at the DynastyProcess snapshot of its week in that league's own column (Superflex or 1QB), picks at the mid slot (`market.trade_ratios`). For every player a side got, the ratio is what the side gave over what it got (in a trade of three or more teams, what left that side). Players are skipped when FAAB is on that side, when the trade is from before the feed or has no pick rows when picks moved, or when the player was worth under 500 that week. A trade whose week's snapshot cannot be read stays unpriced and is tried again. The lists (`market_list`) are per format family and for all dynasty leagues: each player's median ratio over the last 2 years, weighted by recency (a trade's weight halves every 120 days), with how many trades it rests on.

**API.** The site Worker (`web/src/api/`) answers `/api/*` from D1; every other path is the static site. `/api/trades` (scope, any of up to 20 players, season, paged), `/api/market` (Overrated: ratio at least 1.15 with 5+ trades; Underrated: at most 0.85), `/api/market/player`, `/api/players`. The board sends its own format family key, never its league id; other leagues come back by format label only and sides by letter.

## What it does not do

- It does not model your league's trade market; values are one public market and the ladder is where to open.
- It does not simulate rookies or injuries. The trajectory tables carry that uncertainty honestly (year-2 R² around 0.14 in the shipped pool).
- It does not post anything to Sleeper. Read-only.
