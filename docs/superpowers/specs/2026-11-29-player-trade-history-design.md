# Player Trade History Discovery: Design

Workbook story: "Player Trade History Discovery" (`TR-01M8M85WRKXF1FWKD0SXD6FC8V`).

## Why

The owner looks up a player to size up a trade: one they plan to offer or one they have received. Often they suspect
DynastyProcess (or their own league) has the player priced too high or too low, and want evidence. Their league may
never have traded him, so its own League trades view says nothing. Trades of that player in other leagues do.

The question to answer: **what would this player fetch this week?** Everything else on the page serves that number.

## Goals

- On the hosted trade board, search any player and see the trades he was part of across many Sleeper leagues.
- A headline number: what he fetches this week, next to today's DynastyProcess value, with the gap as a percent.
- Every trade behind the number shown as a row, so the owner can judge it.
- The first scan uses only leagues in the owner's format and the last 2 years of trades. When it finds few trades,
  offer **Scan all leagues** and **Scan older trades**.

## Non-goals

- The CLI's static `trade-board.html`. The owner no longer uses it; the search is left out of it (see "Where it lives").
- Changing any grading, pricing or deal rule, or feeding the market number into deals. (The ready story "League market
  adjustment" may use it later.)
- A server, a shared database, or sharing market data between visitors. For now each browser scans and caches for
  itself so the owner can try it out. **Planned next step** once the owner is happy with the results: a scheduled
  GitHub Actions job runs the same scan once a day and ships an anonymized market file per format with the site, as
  `web/scripts/build_data.py` does for the player file. So the reduction (`market_trades`) and the pricing
  (`market_player`) must stay plain Python with no browser assumptions, reusable from that job unchanged.
- Picks as search targets. Picks appear inside trade rows, but only players are searched.

## Anti-goals (a failure even if it works)

- A number that looks precise but rests on one or two odd deals with no warning.
- Old prices passed off as today's: a 2024 trade must never be read as "he is worth X now".
- Strangers' league names, team names or manager names shown on the board, or any league data committed to the repo.
- The board freezing or the report getting slower because of the scan.

## Constraints

- Builds on the fork's `main` (the browser architecture), branch `player-trade-history`.
- The browser architecture's split holds: TypeScript in `web/src/data/` fetches and caches text and does no league
  logic; Python decides what to fetch next and what it means (the `plan` / `build` pattern in `rebuild/web_api.py`).
  Python never touches the network, disk or clock.
- Sleeper's API is public, cannot be searched by player, and rate-limits (the client in `web/src/data/sleeper.ts`
  already backs off on 429 and keeps 8 requests in flight).
- The repo is public: `python .github/scripts/public_data_guard.py` must pass; test data is synthetic
  (`tests/synth_league.py`).
- Checks: Python unittest, the board's node test, web type-check, Vitest and build (`.github/workflows/checks.yml`).

## Approaches considered

1. **Live scan in the hosted board through the engine worker (chosen).** The board asks the worker for a player's
   market; Python plans which leagues and weeks to fetch, TypeScript fetches and caches them, Python prices the
   trades. The scan buttons are real one-click actions. Picked because the owner evaluates offers on the hosted
   board and the worker already offers this round trip.
2. **The CLI pre-scans and embeds the index in the static board.** Instant search, but the scan buttons could only
   print a command to rerun. Dropped: the owner no longer uses the CLI board.
3. **The board crawls in plain JavaScript.** Works without the worker, but duplicates the crawler and pricing in
   JavaScript, which the browser architecture deliberately keeps in Python. Dropped.

## What the owner sees

A new view next to the existing ones: `Trade board | All deals | League trades | Player market`.

```
Player market                                   [ Search a player…        ]

Bijan Robinson  RB · 24                            market ready: 148 leagues
──────────────────────────────────────────────────────────────────────────
Fetches about 9,850 this week        DynastyProcess 8,900        +11%
from 23 trades · your format · last 2 years · most weight on the last 4 months

Date        League            Side got                     Side gave          Paid vs DP
2026-11-02  12T SF half-PPR   Bijan Robinson               2027 R1, Puka N.   1.14×
2026-10-20  your league       Bijan Robinson, 2028 R2      Ja'Marr Chase      1.05×
…
                                    [ Scan older trades ]  [ Scan all leagues ]
```

- With fewer than 5 trades, the headline says so plainly ("Only 3 trades: a rough read") and the two scan buttons
  are shown as the next step. With 5 or more, the buttons stay at the bottom of the list.
- Trades from the owner's own league are labeled "your league". Other leagues are described only by format (size,
  Superflex or 1QB, scoring), never by name, and no manager or team names are shown for them.
- While the market is still being built, the view shows progress ("scanning leagues: 62 of ~150") and the search
  works on what has been scanned so far, saying so.
- No trades at all: say so, and offer the scan buttons.

## How the number works

For each completed trade that moved the player:

1. Price both sides with the DynastyProcess snapshot from the week of the trade (`trade_history.snapshot_for`; the
   same pick pricing as `trade_history.build`), using the column for **that league's** format (Superflex or 1QB).
2. The receiving side's ratio is `value it gave / value it got`, both at that week's prices. Every piece that side
   received shares that ratio (value split in proportion to DynastyProcess value). So "paid 1.14× DP for this
   haul" is the player's ratio in that trade.
3. Skip a trade when the week's values are missing (before the feed, or picks before April 2020), when FAAB moved
   on the receiving side, or when the player's value that week is under 500 (too small to say anything).
4. Combine the ratios as a **recency-weighted median**, half-life 120 days, so this season's trades dominate and one
   lopsided deal cannot drag the number.
5. **Fetches this week = today's DynastyProcess value in the owner's format × that median ratio.** The gap is shown
   as a percent of today's value.

Ratios, not raw prices, are what get combined: an old trade says how the market priced him *relative to
DynastyProcess at the time*, and that relation is carried to today's value. This is what keeps old prices from
being read as today's.

## Where it lives

**Python (`rebuild/market.py`, new; entry points in `rebuild/web_api.py`):**

- `market_plan(lookup, request)`: given the owner's league, the scope (`format` or `all`) and the years (2, or
  older), returns the next batch of Sleeper paths to fetch, or `done`. It runs in rounds: discovery first (the
  snowball in `crawl.discover_pool`: the owner's league's managers, their other leagues, those leagues' managers),
  then each matching league's seasons inside the window (following `previous_league_id`), then those seasons'
  transaction weeks and what pricing picks needs. The `format` scope keeps leagues that pass `league.same_family`
  with the owner's format; `all` keeps any dynasty NFL league. Its stopping rule: 150 leagues, as the crawler's
  default target. A league here means a lineage (one league followed back through its seasons), not a
  league-season. **Scan all leagues** adds up to 150 more leagues outside the owner's format on top of the format
  leagues already scanned; **Scan older trades** widens the window for the leagues already in the market and adds
  no new leagues.
- Rate: the scan stays under about 900 Sleeper requests a minute (Sleeper asks clients to stay under 1,000), on
  top of the existing in-flight cap. A first 150-league, 2-year scan is about 8,000 requests, so roughly 9–10
  minutes; results fill in as leagues arrive. A report run is not rate-limited by this.
- Off-season: discovery also keeps leagues that are `pre_draft` or `drafting` and walks back through
  `previous_league_id` to their completed seasons, so the market works all year. This is a market-only rule
  (a wrapper around `crawl.classify`); the benchmark pool crawl is unchanged.
- `market_trades(lookup, league_id)`: one league-season reduced to its completed trades with what pricing needs
  (date, the league's format column, pieces moved, pick slots if known). This compact record is what the browser
  stores, instead of every week's raw transaction text.
- `market_player(trades, snapshots, values, player_id, now)`: the trade rows and the headline for one player, and
  which snapshots it still needs.
- Discovery and reduction reuse `crawl.classify`, `league.fmt_of` / `same_family` and the pricing helpers in
  `trade_history.py`; any refactoring there keeps the League trades view's output byte-identical.

**Worker (`web/src/engine/protocol.ts`, `worker.ts`, plus a `web/src/report/market.ts` beside `run.ts`):**

- New messages: `market-scan { leagueId, scope, years }` (progress lines, then `scan-done`) and
  `market-player { leagueId, playerId, scope, years }` (one result). A report always goes first: a market message
  queues behind a running report, and a report requested mid-scan pauses the scan, which resumes afterwards. A scan
  killed with its worker (a page reload, Refresh data) starts over from what it already stored, so nothing
  finished is fetched twice.
- The board page keeps its engine worker alive after the report is shown (today `board.ts` terminates it), since
  the scan and the searches run there.
- The scan loop: ask Python for the next batch, fetch it with the existing Sleeper client, hand texts back, repeat.
  It stores each league-season's compact trades under its own key; completed seasons are kept for good, the
  current season follows `collect.ts`'s 30-minute, same-week rule. The discovery result (which leagues are in the
  market) is kept for 7 days per format and scope. Widening the scope or years fetches only what is new.

**Board (`rebuild/templates/board.js`, `board_body.html`, `board.css`; `web/src/ui/board.ts`):**

- `board.ts` exposes a small market bridge on the window (scan, search, progress callbacks) before mounting the
  board, and starts the default scan (owner's format, 2 years) in the background once the report is shown.
- `board.js` shows the Player market view only when the bridge exists, so the CLI's static board is unchanged.
- The search box completes names of players rostered in the owner's league (`DATA.teams[].players`), which are
  the players any offer in that league can involve. No player table crosses from the worker.

## Left to the builder

- The exact shape of the plan rounds and batch sizes, and how progress is counted.
- How `market_trades` represents picks (an exact slot when the season's draft is visible, otherwise the mid slot,
  as `trade_history.build` does).
- Whether the market view also opens from a player's row on a roster (nice to have, not required).
- Test fixtures: synthetic leagues in two formats with known trades, so the ratio, the weighting, the skips and the
  "few trades" offer can be checked exactly.

## Calls made here (owner to confirm)

- "Few trades" means under 5.
- "Scan older trades" goes back 5 years (2 → 5), the feed's useful depth for pricing picks.
- Ratio split in proportion to DynastyProcess value; recency half-life 120 days; median, not mean.
- Skip trades with FAAB on the receiving side and players under 500 value that week.
- 150 leagues (lineages) per scan; "Scan all leagues" adds up to 150 outside the format; discovery cached 7 days.
- Off-season, pre-draft leagues count and are walked back to their completed seasons.
- A report pauses a running scan; a killed scan restarts from what it stored.
- Search covers players rostered in the owner's league.
- The scan is limited to about 900 requests a minute; the first scan takes about 10 minutes, in the background.
- Other leagues shown by format only, no names.
- The board starts the default scan in the background when it opens.
