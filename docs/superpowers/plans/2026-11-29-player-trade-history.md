# Player Trade History Discovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On the hosted trade board, search a player and see his trades across many Sleeper leagues, with "fetches about X this week" against today's DynastyProcess value.

**Architecture:** Pure Python (`rebuild/market.py`) plans the scan, reduces each league-season to its trades, and prices one player. It is reached through two new `web_api` entry points that follow a "missing keys" loop: Python names the keys it lacks, and TypeScript resolves them (from the store, the snapshot feed or Sleeper) and calls again. A scan module in `web/src/report/market.ts` drives that loop in the engine worker, stores the compact results in IndexedDB, and yields to reports. The board page keeps its worker alive and hands `board.js` a small bridge on `window`. A new Player market view appears only when that bridge exists.

**Tech Stack:** Python 3.12 (unittest), Pyodide 314.0.8, TypeScript, Vitest, jsdom, IndexedDB (fake-indexeddb in tests).

**Spec:** `docs/superpowers/specs/2026-11-29-player-trade-history-design.md`

## Global Constraints

- The repo is public. `python .github/scripts/public_data_guard.py` must pass. Test data is synthetic, with short made-up ids ("L1", "U3", "1001").
- Python under `rebuild/` that the browser loads never touches the network, disk or clock, and never imports `requests`, `numpy` or `threading` (`tests/test_web_api.py::BrowserEnvironmentTest`).
- TypeScript in `web/src/data/` and `web/src/report/` does no league logic. It parses a copy of a response only to learn what to fetch next, or to read a stored entry's own status and time.
- The League trades view's output stays byte-identical: `tests/test_web_api.py`, `tests/test_engine.py` and `web/src/engine/python.test.ts` keep passing unchanged.
- The CLI's static board is unchanged. With no bridge on `window`, the Player market view does not exist.
- Values pinned by the spec:
  - `TARGET_LEAGUES = 150` (lineages)
  - `FEW_TRADES = 5`
  - `HALF_LIFE_DAYS = 120`
  - `MIN_PLAYER_VALUE = 500`
  - `YEARS_DEFAULT = 2`, `YEARS_OLDER = 5`
  - `SCAN_PER_MINUTE = 900`
  - discovery cached 7 days
  - a current-season entry follows `collect.ts`'s rule (30 minutes, same NFL week)
- Other leagues are shown by format label only. No league, team or manager names cross into a market result.
- All checks in `.github/workflows/checks.yml` pass.

## Review Focus

1. A player with zero trades in scope: the result says so and offers both scan buttons, and nothing divides by zero. Task 1, `test_no_trades`.
2. A trade predating the feed, or with picks before pick rows existed: it is skipped and counted as skipped, not priced at 0 (which would read as a steal). Task 1, `test_skips_unpriceable_trades`.
3. A Sleeper week that keeps failing during a scan: the scan carries on (the week counts as empty) and never wedges in a loop asking for the same key. Task 2, `test_absent_keys_are_not_asked_again`; Task 3, `scan survives a failing path`.
4. A report requested mid-scan: it runs before the next scan round, and the scan then resumes. Task 4, `a report runs ahead of a running scan`.
5. A search while the market is still being built: it answers from what is stored so far, marked partial. Task 3, `player answers from a partial market`.

---

### Task 1: Price one player from reduced trades

**Files:**
- Create: `rebuild/market.py`
- Modify: `rebuild/trade_history.py` (lift the `pval` closure in `build` out to a module function, `player_value`; `build` calls it, output unchanged)
- Test: `tests/test_market.py`, with a fixture builder `tests/market_fixture.py`

**Interfaces:**
- Produces, in `rebuild/trade_history.py`: `player_value(values: Values, pdb: dict, pid: str) -> int`. It has the same behavior as today's closure, including trying each listed position for two-way players.
- Produces, in `rebuild/market.py`:
  - The constants above.
  - `reduce_season(league: dict, weeks: list[list[dict]]) -> dict`. `league` is Sleeper's `league/<id>` object; `weeks` holds the transaction lists for weeks 1–18. The compact record it returns is `{"lid": str, "season": int, "status": str, "week": int | None, "fmt": {"superflex": bool, "label": str}, "trades": [{"created": int ms, "sides": {"<rid>": {"gets": [{"p": pid, "from": rid} | {"pk": [season, round], "from": rid}], "faab": int}}}]}`, with completed trades only. `label` is like `"12T SF 0.5PPR"` or `"10T 1QB PPR"`, with ` TEP` appended when there is a TE premium. No names and no user ids.
  - `price_player(seasons: list[dict], own_lids: set[str], pdb: dict, values_now: Values, index: list, snapshots: dict[str, str], pid: str, now: datetime, years: int) -> dict`. It returns `{"pid", "name", "pos", "dp_now": int, "fetch": int | None, "gap_pct": int | None, "n": int, "few": bool, "skipped": int, "rows": [{"date": "YYYY-MM-DD", "where": "your league" | label, "got": [str], "gave": [str], "ratio": float, "weight": float}]}`. Rows are newest first.
  - `needed_snapshot_shas(seasons, index, pid, now, years) -> list[str]`.

Pricing rules (the spec's "How the number works"):
- For a trade at time *t* in league-season *s*: `then = snapshot_values(snapshots[sha], s.fmt.superflex, date)`, with the snapshot from `trade_history.snapshot_for(index, t)`.
- Players are priced with `player_value`. A pick `[ps, rnd]` is `then.pick(ps, rnd, (n + 1) // 2, n, s.season, draft_pending=(ps == s.season))`, where n is the league's team count, kept in `fmt` as `teams`.
- R is the side whose `gets` holds `pid`. `got` is the sum of R's gets. `gave` is the other side's gets in a 2-team trade, or the pieces whose `from == R` in a trade with more teams.
- `ratio = gave / got`, rounded to 2 places.
- `weight = 0.5 ** (age_days / 120)`.
- `fetch = round(dp_now * weighted_median)`, and `gap_pct = round((fetch / dp_now - 1) * 100)`. Both are None when `n == 0` or `dp_now == 0`.

- [ ] **Step 1: Write `tests/market_fixture.py`.** It provides:
  - `values_csv(rows: dict[str, int], superflex=True, date="2026-11-01", picks: dict[str, int] | None = None) -> str`, in the feed's columns (see `tests/synth_league.py::CSV_HEADER`);
  - `pdb(players: dict[pid, (name, pos)])`;
  - `league(lid, season, *, teams=12, superflex=True, rec=0.5, prev=None, status="complete")`, a Sleeper league object;
  - `trade(created: datetime, sides: dict[rid, list[pid or (season, round)]], faab=None)`, a Sleeper transaction with `adds`/`drops`/`draft_picks`/`roster_ids`.
- [ ] **Step 2: Write the failing tests** in `tests/test_market.py`:
  - `test_reduce_keeps_completed_trades_only_and_no_names`: one complete trade, one failed trade and one waiver give 1 trade. The compact JSON contains no `"display_name"`, `"metadata"`, `"user_id"` or `"owner_id"`. `fmt.label == "12T SF 0.5PPR"`.
  - `test_ratio_is_what_the_side_gave_over_what_it_got`: R gets the player (DP 4000 then), gives a player worth 4400 then, so `rows[0].ratio == 1.1`. With `dp_now` 5000, `fetch == 5500` and `gap_pct == 10`.
  - `test_haul_shares_one_ratio`: R gets the player (3000) plus 1000 of filler and gives 5000, so `ratio == 1.25`.
  - `test_weighted_median_favors_recent`: ratios 1.5 (10 days ago), 1.4 (20 days), 0.5 (600 days), 0.6 (700 days). The median is 1.4, and the 600-day row's `weight` is about 0.031.
  - `test_skips_unpriceable_trades`: a trade before the first index date, a pick trade whose snapshot has no PICK rows, FAAB on R's side, and a player worth 400 then. Result: `n == 0` and `skipped == 4`.
  - `test_years_window`: trades 500 and 900 days old with `years=2` give `n == 1`.
  - `test_three_team_gave_is_what_left_R`: R's gave counts only pieces with `from == R`.
  - `test_own_league_rows_say_your_league`: `own_lids` contains the season's lid, so `where == "your league"`. Otherwise `where == fmt label`.
  - `test_no_trades`: `n == 0`, `few is True`, `fetch is None`, `rows == []`.
  - `test_few_flag`: 4 trades give `few is True`; 5 give `False`.
  - `test_player_value_lifted_unchanged`: for every trade in the synthetic league (`tests/synth_league.make_inputs()`), `trade_history.build` output equals a copy saved before the refactor. Compare with `engine.build_report` stages, as `tests/test_engine.py` does.
- [ ] **Step 3: Run** `python -m unittest tests.test_market -v`. Expected: FAIL with an ImportError for `rebuild.market`.
- [ ] **Step 4: Implement** `player_value`, then `reduce_season`, `price_player` and `needed_snapshot_shas`. The weighted median: sort by ratio, and take the first ratio where cumulative weight ≥ half the total.
- [ ] **Step 5: Run** `python -m unittest discover tests -v`. Expected: all PASS.
- [ ] **Step 6: Commit** `feat: price a player from reduced trades across leagues`

### Task 2: Plan the scan, and the two `web_api` entry points

**Files:**
- Modify: `rebuild/market.py` (planner), `rebuild/web_api.py` (entry points)
- Test: `tests/test_market.py` (planner), `tests/test_web_api.py` (entry points, browser imports)

**Interfaces:**
- Consumes: Task 1's `reduce_season`, `price_player`, `needed_snapshot_shas`.
- Key protocol, used only by the market entry points:
  - `lookup(key)` returns text when the key has been resolved, or `None` when it has not been tried yet.
  - TypeScript answers a key it tried and found absent (store miss, 404, or a failure after retries) with the literal text `"null"`.
  - Python treats `"null"` as absent and lists `None` keys as `missing`.
- Store-backed keys:
  - `market/pool/<scope>`: JSON `{"lids": [current-season league ids], "built": iso}`, where scope is `format` or `all`.
  - `market/season/<lid>`: one `reduce_season` record.
- Produces, in `rebuild/market.py`:
  - `scan_step(lookup, league_id: str, scope: str, years: int, season_now: int) -> dict`. It returns `{"missing": [keys], "reduced": {lid: record}, "pool": {"lids": [...]} | None, "done": bool, "progress": {"found": int, "target": 150, "seasons_done": int, "seasons_total": int, "phase": "discover" | "seasons" | "trades"}}`.
- Produces, in `rebuild/web_api.py`:
  - `market_plan(lookup, request_json: str) -> str`. The request is `{"league_id", "scope", "years", "season"}`, and the JSON returned is `scan_step`'s.
  - `market_player(lookup, request_json: str) -> str`. The request is `{"league_id", "player_id", "scope", "years", "now": iso}`. It returns `{"missing": [keys]}` until everything is present, then `{"ok": true, "result": price_player(...) + {"partial": bool, "leagues": int}}`, or `{"ok": false, "message"}`.
  - `partial` is true when the pool is not yet built or some pool seasons are not yet reduced.
  - `scope == "all"` uses both pools.

Planner rules:
- **Discover.**
  - Run only when `market/pool/<scope>` is `"null"`.
  - It works level by level from the own league's users (`league/<id>/users`), reading `user/<uid>/leagues/nfl/<season_now>`.
  - A league is in scope for `format` when it is an NFL league with status in `in_season`, `complete`, `pre_draft` or `drafting`, and `league.same_family(own_fmt, fmt_of(lg))`. It is in scope for `all` when it is an NFL dynasty league (`settings.type == 2`) not in the format family.
  - The next level's users come from in-scope leagues' `league/<id>/users`. If a level adds no in-scope league, use the out-of-scope leagues seen.
  - Stop at 150 in-scope leagues, or when there are no users left.
  - Then return `pool`, and keep the discovery texts out of `reduced`.
  - Wrap `crawl.classify` rather than changing it.
- **Seasons.** For each pool lid, plus the own league, follow `previous_league_id` through `league/<id>` while `season >= season_now - years`.
- **Trades.**
  - A league-season with `market/season/<lid>` present (not `"null"`) is done. TypeScript decides whether a stored current season is stale, and answers `"null"` if it is.
  - Otherwise ask for `league/<lid>/transactions/<w>` for w = 1–18. When all 18 are present, put `reduce_season(...)` in `reduced`.
- **Batching.** Each step returns at most 400 missing keys.

- [ ] **Step 1: Write the failing tests.**
  - `test_scan_runs_to_done`: a synthetic world of 3 users and 4 leagues (2 in format, 1 other format, 1 redraft). A test resolver answers each missing key from a dict, or with `"null"`, and loops until done. Expected: the pool `lids` hold the 2 format leagues, every in-window season is reduced, and it finishes in fewer than 12 steps.
  - `test_all_scope_skips_the_format_family`: `scope="all"` pools only the other-format dynasty league.
  - `test_pre_draft_leagues_walk_back`: an in-format `pre_draft` league with `previous_league_id` gets its complete previous season reduced.
  - `test_target_caps_the_pool`: patch `TARGET_LEAGUES = 1`, and the pool has 1 lid.
  - `test_absent_keys_are_not_asked_again`: every transactions key answers `"null"`. The scan still reaches done, with empty `trades`, and no key appears in `missing` twice across steps.
  - `test_cached_pool_skips_discovery`: with `market/pool/format` given, no `user/` key is ever missing.
  - `test_market_player_asks_then_answers` (in `test_web_api.py`): the first call returns `missing` for the pool, seasons and snapshots. After they are resolved, `ok` is true, `partial` is false, and the `fetch` number matches Task 1's rule.
  - `test_market_player_partial`: one pool season is `"null"`, so `partial` is true and the remaining trades are priced.
  - Extend `BrowserEnvironmentTest`: the bundle-run subprocess also calls `market_plan` once.
- [ ] **Step 2: Run** `python -m unittest tests.test_market tests.test_web_api -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** `scan_step` in `market.py`, and `market_plan`/`market_player` in `web_api.py`. They reuse `_Responses` with a recording lookup wrapper: `None` goes to `missing`, and `"null"` reads as absent.
- [ ] **Step 4: Run** `python -m unittest discover tests -v`. Expected: all PASS.
- [ ] **Step 5: Commit** `feat: plan the market scan and answer player lookups from Python`

### Task 3: Scan loop and player lookup in the browser

**Files:**
- Modify: `web/src/data/sleeper.ts` (`perMinute` option), `web/src/engine/python.ts` (bindings)
- Create: `web/src/report/market.ts`
- Test: `web/src/data/sleeper.test.ts`, `web/src/report/market.test.ts`, `web/src/engine/python.test.ts`

**Interfaces:**
- Consumes: Task 2's `market_plan`/`market_player` JSON shapes.
- Produces:
  - `createSleeper({..., perMinute?: number})`: request starts are spaced at least `60000 / perMinute` ms apart. With no `perMinute`, behavior is unchanged.
  - `Engine.marketPlan(lookup, req: MarketScanRequest & { season: number }): MarketStep`
  - `Engine.marketPlayer(lookup, req: MarketPlayerRequest & { now: string }): MarketPlayerReply`
  - Types exported from `python.ts`:
    - `MarketScope = "format" | "all"`
    - `MarketScanRequest = { leagueId: string; scope: MarketScope; years: number }`
    - `MarketPlayerRequest = MarketScanRequest & { playerId: string }`
    - `MarketProgress = { found: number; target: number; seasonsDone: number; seasonsTotal: number; phase: string }`
    - `MarketResult` mirrors Task 2's result in camelCase only where TypeScript reads it: `fetch`, `dpNow`, `gapPct`, `n`, `few`, `partial`, `rows`. The bindings map keys.
  - In `report/market.ts`:
    - `runMarketScan(req: MarketScanRequest, deps: Deps & { gate?: () => Promise<void> }, onProgress: (p: MarketProgress) => void): Promise<MarketProgress>`
    - `marketPlayer(req: MarketPlayerRequest, deps: Deps): Promise<MarketResult>`
    - `Deps` comes from `run.ts`.

Rules:
- Store keys:
  - `market:pool:<leagueId>:<scope>` holds `{ text, stored }`, reused for 7 days.
  - `market:season:<lid>` holds `{ text, stored, status, week }`. When the record's status is `complete` it is reused for good. Otherwise it is reused for 30 minutes and only within the same NFL week, read from `state/nfl`.
- Each round:
  1. Await `gate`.
  2. Call `marketPlan`.
  3. Write each `reduced` record and the `pool`.
  4. Resolve every `missing` key and add it to the in-memory texts:
     - `market/` keys come from the store, or `"null"`;
     - `snapshot/` keys come from `snapshotCsv`;
     - anything else is fetched from Sleeper with `perMinute: 900`, and a `null` or `SleeperError` becomes `"null"`.
  5. Drop the raw transaction texts of reduced seasons from memory.
  6. Report progress.
- The loop stops when the plan returns `done`.
- `marketPlayer` runs the same missing-keys loop against `marketPlayer`. Its lookup also holds `players`, `values_csv` and `snapshot_index` (as `run.ts` loads them) and the own league's `league/<id>` and `league/<id>/users`.

- [ ] **Step 1: Write the failing tests.**
  - `sleeper.test.ts`: "spaces request starts by perMinute", using a fake clock in `sleep`. 3 calls at `perMinute: 60` start ≥ 1000 ms apart.
  - `market.test.ts`, with a fake engine whose `marketPlan` asks for two keys and then reports done:
    - `scan stores reduced seasons and the pool`
    - `scan resumes from stored seasons`: a second run asks Sleeper for nothing already stored and complete.
    - `a stale current season is fetched again`: stored 31 minutes ago, so it is answered as `"null"`.
    - `scan survives a failing path`: Sleeper 500s ×4 on one key, which becomes `"null"`, and the scan finishes.
    - `gate pauses between rounds`
    - `player answers from a partial market`: the fake engine returns `partial: true`, and so does the result.
  - `python.test.ts`: "plans a market scan and prices a player under Pyodide". Run the real engine over a tiny synthetic world from `tests/make_web_fixture.py`, extended with a `market` source; reuse the same fixture shape Task 2's tests use. It must reach `done` and price a player.
- [ ] **Step 2: Run** `cd web && pnpm test`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `cd web && pnpm typecheck && pnpm test`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: run the market scan and player lookups in the engine worker`

### Task 4: Worker messages and priority

**Files:**
- Modify: `web/src/engine/protocol.ts`, `web/src/engine/worker.ts`, `web/src/engine/client.ts`
- Test: `web/src/engine/protocol.test.ts`, `web/src/engine/client.test.ts`

**Interfaces:**
- Consumes: Task 3's `runMarketScan` and `marketPlayer`.
- Produces:
  - Requests: `{ id, type: "market-scan" } & MarketScanRequest` and `{ id, type: "market-player" } & MarketPlayerRequest`.
  - Responses: `{ id, type: "market-progress", progress: MarketProgress }`, `{ id, type: "market-scanned", progress: MarketProgress }` and `{ id, type: "market-player", result: MarketResult }`.
  - `createHandler(run: Runner, market?: MarketRunner)`, where `MarketRunner = { scan(req, onProgress, gate): Promise<MarketProgress>; player(req): Promise<MarketResult> }`.
  - The client gains `marketScan(req, onProgress): Promise<MarketProgress>` and `marketPlayer(req): Promise<MarketResult>`.
- Priority: the handler counts running reports. The `gate` it gives a scan resolves only when no report is running. A `market-player` request runs at once, since it only reads.

- [ ] **Step 1: Write the failing tests.**
  - `a report runs ahead of a running scan`: the scan's second round waits until the report resolves.
  - `market-scan posts progress then market-scanned`
  - `market-player answers once`
  - `a market failure is an error reply`
  - Client tests for the two methods.
- [ ] **Step 2: Run** `cd web && pnpm test`. Expected: FAIL.
- [ ] **Step 3: Implement.** `worker.ts` passes real `deps` (the same `store` and `engine` as reports).
- [ ] **Step 4: Run** `cd web && pnpm typecheck && pnpm test`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: market messages in the engine worker, reports first`

### Task 5: The Player market view

**Files:**
- Modify: `web/src/ui/board.ts`, `rebuild/templates/board.js`, `rebuild/templates/board_body.html`, `rebuild/templates/board.css`
- Test: `web/src/ui/board.test.ts`, `web/src/ui/start-board.test.ts`

**Interfaces:**
- Consumes: Task 4's client methods.
- Produces `window.__MARKET__`, set by `board.ts` before `mountBoard`:
  ```ts
  type MarketBridge = {
    player(playerId: string, scope: MarketScope, years: number): Promise<MarketResult>;
    scan(scope: MarketScope, years: number): Promise<MarketProgress>;
    onProgress(cb: (p: MarketProgress) => void): void;
    progress(): MarketProgress | null;
  };
  ```

Behavior:
- `startBoard` no longer terminates the worker after a report. After mounting, it starts `scan("format", 2)` in the background. Its errors are swallowed into a progress state with `phase: "failed"`.
- `board_body.html` gains `<section id="market" aria-label="Player market" hidden></section>`.
- In `board.js`, the views bar adds `Player market` when `window.__MARKET__` exists (`sel.view === "market"`). The view has:
  - a search input with a `<datalist>` of every rostered player in `DATA.teams` (name · pos · team);
  - the progress line ("scanning leagues: 62 of ~150", or "market ready: 148 leagues");
  - the headline (`Fetches about {fetch} this week`, `DynastyProcess {dpNow}`, gap as `+11%`/`−4%`, "from {n} trades · your format | all leagues · last {years} years · most weight on the last 4 months");
  - the rows table, using the League trades table classes and `data-l` labels for the narrow layout;
  - the two buttons, **Scan older trades** (years 5) and **Scan all leagues** (scope `all`).
- With `few`, the headline reads `Only {n} trades: a rough read` and the buttons sit right under it. With `n == 0` it reads `No trades found for {name}` and shows the buttons.
- With `partial`, the line under the headline adds "· still scanning, more to come".
- A button press calls `bridge.scan`, then re-queries the player. A scope or years choice is kept in `sel.market` and saved like other selections.
- Every name goes through `esc`.

- [ ] **Step 1: Write the failing tests** in `board.test.ts`, mounting with a fake bridge:
  - `shows Player market only with a bridge`
  - `search lists every rostered player`
  - `renders the headline and rows for a result`: fetch 5500 vs DP 5000 shows `+10%`.
  - `few trades puts the scan buttons under the headline`
  - `scan all leagues scans then asks again with scope all`
  - `escapes names in market rows`

  And in `start-board.test.ts`:
  - `keeps the worker after the board mounts and starts the format scan`
  - `a failed background scan shows as failed, not as an error page`
- [ ] **Step 2: Run** `cd web && pnpm test`. Expected: FAIL.
- [ ] **Step 3: Implement.** Keep `node --test tests/board_weights.test.js` passing.
- [ ] **Step 4: Run** `cd web && pnpm typecheck && pnpm test && pnpm build`, plus `python -m unittest discover tests` and `node --test tests/board_weights.test.js`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: Player market view on the hosted board`

### Task 6: Docs, full checks, PR, staging

**Files:**
- Modify: `docs/DESIGN.md` (a "Player market" section with the pricing rules and the scan limits), `README.md` (one line in "What it does", marked as hosted board only)

- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** Run every step of `.github/workflows/checks.yml` locally, including `python .github/scripts/public_data_guard.py`. Expected: all pass.
- [ ] **Step 3:** Commit `docs: the player market`, push `player-trade-history` to `fork`, and open a PR into `dgoings/the-rebuild` `main`.
- [ ] **Step 4:** Run `gh workflow run deploy.yml -R dgoings/the-rebuild --ref player-trade-history -f environment=staging`. Watch the run until it finishes, and report the staging URL.
