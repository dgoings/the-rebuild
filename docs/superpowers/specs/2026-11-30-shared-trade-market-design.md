# Shared trade market: design

Date: 2026-11-30. Builds on PR #9 (player trade history), which is not merged yet.

## Why

PR #9 made each browser crawl Sleeper for itself: every visitor runs the same long scan of the same public data, and the
result lives only in that browser. The owner wants the scan done once, on Cloudflare, stored where every visitor can
query it, and kept fresh by a daily job — not by GitHub Actions. With the data shared, two features follow:

- **League Trades** (the existing tab) can show trades beyond the owner's league: filter the trade history by player,
  and widen it to same-format leagues, then to all leagues the crawl reached.
- **Player market** (PR #9's tab) stops listing single trades (League Trades does that now) and instead highlights
  **Overrated** players (trading for well above their DynastyProcess value: sell them if you have them) and
  **Underrated** players (trading well below it: buy them from someone who has them).

The owner sees this as the base for many later features built on the shared trade data.

## Goals

- One shared store of reduced trades (D1), filled by a crawl that runs on Cloudflare.
- A one-time historical backfill run from the owner's laptop and loaded into D1 by hand.
- A daily Cloudflare Workflow that keeps it current.
- A small read-only query API the board calls.
- League Trades: a cumulative player filter and two wider scopes.
- Player market: Overrated / Underrated lists, plus PR #9's single-player lookup.

## Non-goals

- Crawling "every Sleeper league". Sleeper has no list of leagues; the only way in is the snowball (league → managers →
  their leagues). Reach stays what PR #9's scan reaches.
- Crawling outward from new users as they join, and limits on how far or how often. Later, once there are users.
- Accounts, logins, writes from the browser. The API is read-only.
- A daily GitHub Action for the crawl. (GitHub Actions still deploys the site and the crawler, as today.)

## Anti-goals (would make this a failure even if it works)

- Hammering Sleeper's free API. The crawler stays well under Sleeper's published 1,000 calls/minute.
- Exposing other leagues' identities: no league ids, league names, manager names, team names or user ids leave the API.
  Trades from other leagues are shown by format label only ("12T SF 0.5PPR").
- Committing league ids, names or crawled data to the public repo. The seed league ids live in a Cloudflare setting;
  backfill output stays out of git. `.github/scripts/public_data_guard.py` must keep passing.
- Slow filter clicks on League Trades.

## Approaches considered

- **A. Python crawler Worker + TypeScript API in the site Worker (chosen).** A new Python Worker holds the Workflow and
  runs the existing `rebuild/market.py` (standard library only, so it runs on Cloudflare's Pyodide unchanged). The site
  Worker gains a small TypeScript entry that serves the static assets as now plus read-only SQL endpoints. Two Workers to
  deploy; the API is thin SQL, so no logic is duplicated.
- **B. One Python Worker for pages, API and Workflow.** One language and one deploy, but Python Workers start Pyodide
  on wake-up, so the first API call after a quiet spell is slow — on every filter click of the most-used page.
- **C. Port the crawl to TypeScript.** Duplicates discovery and pricing that already live (tested) in Python and breaks
  the project rule that Python decides what to fetch. Dropped.

Storage: **D1**, chosen by the owner over R2 files so the board asks for exactly the trades it wants ("trades with
player X") instead of downloading a whole format's file. Durable Objects were considered and rejected: they serialize
access through one instance in one place, which suits shared *mutable* state; this data is written once a day and read
many times.

## The decided parts

### Crawl reach

Seeds are a short list of league ids — the owner's and their build partner's leagues — stored as a Worker variable /
secret on the crawler (per environment), never in the repo. From each seed the crawl does exactly what PR #9's
`scan_step` does, for both scopes:

- `format`: leagues where `league.same_family` holds with the seed's format, up to `TARGET_LEAGUES` lineages;
- `all`: dynasty, non-best-ball leagues outside that family, within the same discovery budgets
  (`MAX_DISCOVERY_USERS`, `OUT_OF_SCOPE_USERS`);
- each lineage walked back through `previous_league_id`.

Window: the backfill reads **5 years** (`YEARS_OLDER`), since it runs once. The daily job keeps that window; rows
older than 5 years are left in place, not re-read. *(Builder's call.)* The market lists and the single-player lookup use
the last **2 years** (`YEARS_DEFAULT`), recency-weighted as in PR #9; League Trades' wider scopes show everything stored,
with the Season filter to narrow it. PR #9's "Scan older trades" switch goes away.

### Backfill (laptop, one time)

A Python script under `web/scripts/` (or `scripts/`) runs the same scan with plain `requests` against Sleeper (≤ 900
calls/minute as today), prices every trade (below), and writes a SQL file to a git-ignored folder. The owner loads it with
`wrangler d1 execute <db> --remote --file …` per environment. The same script is the recovery path if D1 is ever wiped.

### Daily Workflow (Cloudflare)

A Python Worker `the-rebuild-crawl` (staging: `the-rebuild-crawl-staging`) with a Python Workflow started by a cron
schedule once a day. Each day:

1. For every league-season whose status is not `complete`, re-read its transaction weeks that can still change (the
   current NFL week and the one before; a season that has turned `complete` is read once more in full and then frozen).
2. Once a week, re-run discovery from each seed so new leagues and new seasons (rollovers) join.
3. Price new trades and recompute the market lists.

Pacing: a lower rate than the browser's, about 300 calls/minute, set as a constant. Work is split into Workflow steps
small enough to stay inside the per-step CPU limit and the 1 MiB step-output limit (steps write to D1 and return small
summaries). Fetched raw texts the scan needs across steps are kept in a cache the builder chooses (a D1 table or R2),
honouring PR #9's TTLs (pool 7 days; in-season weeks re-read daily; completed seasons forever).

DynastyProcess values history: the crawler reads `snapshot_index.json` from the site's own `/data/` and the snapshot
CSVs from DynastyProcess's public GitHub raw files, as the browser does now, caching each (they never change).

### Pricing (shared by backfill and daily job)

Exactly PR #9's rules (`price_player`): each trade priced at the snapshot of its week in that league's own SF or 1QB
column; picks at the mid slot; the receiving side's ratio = gave / got; 3+ team trades use what left that side; the same
skips (no snapshot, no pick rows when picks moved, FAAB on the receiving side, player under 500 that week, a side worth 0).
The result per (trade, received player) is a ratio row stored in D1, so the API and the lists never need snapshots.
The "then" value of every piece is stored too, so trade cards can show values at the time.

### Data model (D1)

Indicative, the builder may reshape:

- `league_season`: lid, season, status, previous lid, format fields needed to evaluate `same_family` (teams, dynasty,
  keeper, superflex, rec, te_prem (bool), best_ball) and the format label, last read.
- `trade`: an opaque id, lid, season, week, created.
- `piece`: trade, receiving roster, sending roster, kind (player / pick), player id or pick season+round, value then.
- `player_price`: trade, player id, ratio, created (only rows that passed the skips).
- `market_list`: precomputed for every format family present in the data and for "all": player id, weighted median
  ratio, n, as of. The 5-trade minimum keeps thin families' lists short or empty. *(Builder's call: the Python job
  computes the weighted median, so the API stays plain SQL.)*
- Indexes so "trades containing any of players P1…Pn, in scope S, season Y" is one indexed query.

Separate D1 databases for staging and production, with migrations applied by the deploy job (`wrangler d1 migrations
apply`). **Staging data (owner's choice, option A):** the same backfill file is loaded into both databases; the daily
crawl runs on staging only while the owner tries it out, and production's schedule is switched on when it is promoted.

### Query API (site Worker, TypeScript)

The site Worker gets a `main` script: requests under `/api/` go to it; everything else is served from assets exactly as
today (`not_found_handling` unchanged). Read-only, GET, JSON. The site runs on a workers.dev address, where Cloudflare's edge cache does not apply, so
responses carry a short `Cache-Control` for the browser only; D1 reads are expected to be fast enough.

- `GET /api/trades?league=<own league id>&scope=format|all&players=<pid,pid…>&season=<yyyy>&before=<cursor>` — trades
  from other leagues in the scope that contain any of the players (players optional), newest first, paged. The own
  league id is used only to look up its format (its row in `league_season`, or Sleeper if it is not crawled); the own
  league's own trades are excluded (the board already has them). Each trade: date, season, week, format label, sides
  by anonymous label ("Side A", "Side B"…) with each piece (player id or pick, value then).
- `GET /api/market?league=<id>&scope=format|all` — the Overrated and Underrated lists for that format family.
- `GET /api/market/player?league=<id>&pid=<id>&scope=format|all` — one player's weighted median ratio, n and his recent
  ratio rows (PR #9's single-player lookup).

"Same format" means `same_family` with the requesting league's format, evaluated in SQL from the stored fields.

### League Trades tab (board)

- Everything it shows today stays, built in the browser from the owner's league as now.
- The trade history's filters gain **Player**: a search over all players (Sleeper's table the site already serves),
  added as removable chips; a trade shows if it contains any chosen player. Works in every scope.
- Two buttons widen the history: **Same-format leagues** and **All leagues**. In a wider scope the list shows the own
  league's matching trades plus the API's trades from other leagues; the Owner filter applies to the own league only.
- Other leagues' trade cards: date, format label, each side's pieces with value then and now. "Now" is priced in the
  trade's own SF or 1QB column, from today's values feed, which carries both columns. *(Builder's call: a 1QB trade
  shown with Superflex values would mislead.)* No names, no points-after, no verdict columns that need the league's
  rosters.

### Player market tab (board)

- Two lists, **Overrated** and **Underrated**, from same-format leagues by default with a switch to all leagues.
- A player qualifies with at least `FEW_TRADES` (5) priced trades in the window and a weighted median ratio at least
  15% from DP either way. Both thresholds are constants, expected to be tuned on real data.
- Each row: player, position, DP now, what he fetches (DP now × median ratio), gap %, n trades.
- Ownership tags from the board's rosters: an overrated player on the owner's roster is tagged "yours — sell"; an
  underrated player on another roster names the team that has him.
- A visitor whose format family has no list yet sees an empty state that offers the "all leagues" lists.
- PR #9's single-player search stays on this tab (headline only, no trade list; League Trades shows the trades).
- Lists are recomputed after each daily crawl; the tab loads with one API call.

### What goes away from PR #9

The in-browser scan (`runMarketScan`, the board's market bridge and scan queue, the worker's `market-scan` message, the
browser store keys under `market:`, Sleeper `perMinute` pacing if nothing else uses it) is replaced by the API. The
Python scan and pricing in `rebuild/market.py` are kept and reused by the crawler and backfill.

### Branching and delivery

Work goes on the same branch as PR #9 (`player-trade-history`) and updates that PR; deployed to staging for the owner
to try.

## Left to the builder

- Exact D1 schema, indexes and paging cursor.
- Where the crawler keeps raw fetched texts between steps (D1 table vs R2), and how steps are batched.
- How the Python Worker packages `rebuild/` (copy at build time vs a package).
- The exact daily cron time and edge cache TTLs.
- How the board's player search is presented, within the cumulative-chips behavior above.
- How the market lists handle players with no DP value today (likely: left out).
