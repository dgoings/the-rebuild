# Shared Trade Market Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Crawl the reachable Sleeper trade market once into D1 (laptop backfill + daily Cloudflare Workflow), serve it
through a read-only API in the site Worker, and use it on the League Trades tab (player filter, wider scopes) and the
Player market tab (Overrated / Underrated, single-player lookup), replacing PR #9's in-browser scan.

**Architecture:** One async Python crawl core (`rebuild/crawler.py`) over a tiny I/O protocol (fetch a key, read SQL,
write SQL) runs in three hosts: CPython tests (sqlite3 + fixture texts), the laptop backfill (sqlite3 + urllib), and a
Python Worker Workflow (D1 + Workers fetch). The site Worker gets a TypeScript `main` that answers `/api/*` from D1 and
leaves every other path to the static assets. board.js talks to the API through `window.__MARKET__`.

**Tech Stack:** Python 3.12 stdlib, Cloudflare Python Workers + Workflows, D1 (SQLite), TypeScript Worker, Vitest
(`node:sqlite` for API tests), jsdom.

**Spec:** `docs/superpowers/specs/2026-11-30-shared-trade-market-design.md`

## Global Constraints

- No league ids, league/manager/team names or user ids leave the API; other leagues show a format label only.
- Never commit league ids, crawled data, `out/`, `cache/`. Seeds live in the crawler's `SEEDS` secret (comma-separated league ids). `python .github/scripts/public_data_guard.py` passes.
- Test data is synthetic (`tests/market_fixture.py`).
- Sleeper pacing: laptop ≤ 900 calls/minute, Worker ≤ 300 calls/minute.
- Backfill window 5 years (`YEARS_OLDER`); market lists and single-player lookup use 2 years (`YEARS_DEFAULT`), half-life 120 days.
- A list row needs n ≥ `FEW_TRADES` (5) and |ratio − 1| ≥ 0.15.
- Staging: daily cron on; production: crawler deployed with no cron until promoted. Same backfill SQL loaded into both D1s.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A Sleeper week that fails to load during refresh must not delete stored trades or freeze an in-season season as complete — Task 2 test `test_refresh_keeps_trades_when_week_fails`.
2. A trade newer than the newest snapshot stays unpriced and is priced on a later run, not dropped — Task 1 test `test_unpriced_trade_is_retried`.
3. Many player chips: D1 allows 100 bound parameters, so the API caps `players` at 20 and the board stops adding chips at 20 — Task 4 test `caps players at 20`.
4. A visitor whose family has no rows gets empty lists, not an error — Task 4 test `unknown family gives empty lists`.
5. Hostile names from Sleeper render as text — Tasks 5/6 tests feed `<img onerror>` names.

---

### Task 1: D1 schema and the Python market store

**Files:**
- Create: `web/migrations/0001_market.sql`
- Create: `rebuild/market_store.py`
- Modify: `rebuild/market.py` (add `tid`, `week` to reduced trades; add `family_key`; replace `price_player` with `trade_ratios`; delete `player_lookup`)
- Test: `tests/test_market_store.py`, `tests/test_market.py`

**Interfaces:**
- Produces:
  - Schema tables: `league_season(lid PK, season, status, prev, root, family, dynasty, best_ball, superflex, teams, label, read_at)`, `trade(tid PK, lid, season, week, created, priced)`, `piece(tid, side, src, kind 'p'|'pk', pid, pick_season, pick_round, value_then)`, `side(tid, side, faab)`, `player_price(tid, pid, ratio, created, PK(tid,pid))`, `player(pid PK, name, pos, sf, oneqb)`, `pick_value(season, round, teams, superflex, value)`, `market_list(family, pid, ratio, n, asof, PK(family,pid))`, `kv(k PK, v, at)`; indexes on `trade(created)`, `trade(lid)`, `piece(pid)`, `piece(tid)`, `player_price(pid)`, `league_season(family)`.
  - `market.family_key(fmt: dict) -> str` = `f"{teams}|{'sf' if superflex else '1qb'}|{rec:g}|{'tep' if te_prem else 'no'}|{'dyn' if dynasty else 'keep' if keeper else 'red'}"`; equal keys ⇔ `same_family` (target not best ball).
  - `market.trade_ratios(s, t, pdb, then) -> (pieces_then: dict[(rid, index)] -> int, ratios: list[(rid, pid, ratio)], skipped: int)` — PR #9's per-trade rules, unchanged.
  - `market_store.statements_for_season(rec: dict, league: dict, root: str, now_iso: str) -> list[tuple[str, tuple]]` (upserts; never deletes trades).
  - `market_store.price_statements(rows, pdb, index, snapshots) -> list[tuple[str, tuple]]` where `rows` are unpriced trades with their pieces (as read by `market_store.UNPRICED_SQL`); sets `priced=1` only when a snapshot exists for the trade's week.
  - `market_store.SCHEMA_PATH` (the migration file path) for tests.

- [ ] **Step 1: Write failing tests** in `tests/test_market_store.py` (sqlite3 in-memory, `executescript(open(SCHEMA_PATH).read())`):
  `test_family_key_matches_same_family` (L1 vs L2 equal, L1 vs L3 differ), `test_season_upsert_is_idempotent` (apply twice → same row counts), `test_upsert_never_deletes_trades` (store week 1 then a record with no trades → trade still there), `test_prices_trade_like_pr9` (fixture trade 1001↔1002 at values 5000/4000 → `player_price` ratio for side receiving 1001 = 0.8), `test_unpriced_trade_is_retried` (index lacks a snapshot for the week → `priced=0`, no `player_price`; add snapshot → priced next call), `test_no_names_stored` (no column holds "Manager"/"Secret").
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_market_store -v` → FAIL (module missing).
- [ ] **Step 3: Implement** the migration, `market_store.py`, and the `market.py` changes. Move PR #9's `price_player` tests to `trade_ratios` (same expectations per trade).
- [ ] **Step 4: Run** `.venv/bin/python -m unittest discover -s tests -v` → PASS.
- [ ] **Step 5: Commit** `feat: D1 schema and market store`.

### Task 2: Async crawl core

**Files:**
- Create: `rebuild/crawler.py`
- Test: `tests/test_crawler.py`

**Interfaces:**
- Consumes: Task 1, `market.scan_step`.
- Produces:
  - I/O protocol (duck-typed): `async io.get(key) -> str | None` (keys as PR #9: `league/<id>`, `league/<id>/users`, `league/<id>/transactions/<w>`, `user/<uid>/leagues/nfl/<season>`, `state/nfl`, plus `players`, `snapshot_index`, `snapshot/<sha>`, `values_csv`); `async io.all(sql, params) -> list[dict]`; `async io.run(stmts: list[tuple[str, tuple]]) -> None`.
  - `crawler.url_for(key: str, site: str) -> str` (Sleeper keys → `https://api.sleeper.app/v1/<key>`, `players`/`snapshot_index` → `<site>/data/players.json` / `<site>/data/snapshot_index.json`, `snapshot/<sha>` and `values_csv` → feeds as `web/src/data/feeds.ts`).
  - `async crawler.discover(io, seed, scope, now, years=YEARS_OLDER) -> dict` — drives `scan_step` to done with an in-memory memo; `market/pool/<scope>` comes from `kv` key `pool/<seed>/<scope>` when younger than 7 days; `market/season/<lid>` answers non-null for stored seasons; new reduced seasons are written and priced. Returns `{"seasons_new": int, "calls": int}`.
  - `async crawler.refresh(io, now) -> dict` — for stored seasons not `complete`: re-read the league object and weeks `max(1, w-1)..w` (w from `state/nfl`, clamped 1..18); if the league is now `complete`, read all 18 weeks once; a week that comes back `None` leaves stored trades alone and keeps the season non-complete. Prices unpriced trades.
  - `async crawler.reprice_now(io, now) -> None` — writes `player` rows (name, pos, sf, 1qb values today) for every pid in `piece`/`player_price`, and `pick_value` for seasons after the NFL season, rounds 1–5, every `teams` in `league_season`, mid slot.
  - `async crawler.compute_lists(io, now) -> None` — rewrites `market_list` for each family and `all` (dynasty, not best ball) from `player_price` rows within 2 years, weighted median with half-life 120 days, every player with n ≥ 1.
  - `async crawler.crawl(io, seeds, now, discover_due: bool) -> dict` (refresh, discover each seed × scope when due, reprice_now, compute_lists); the Workflow calls the phases as separate steps instead.

- [ ] **Step 1: Write failing tests** with `asyncio.run` and a `FakeIO` (texts from `market_fixture.world()` plus fixture values/snapshot texts; sqlite3 from the migration): `test_discover_stores_format_and_all_pools` (L2, L5, L5p under format; L3 under all; L4 never), `test_discover_reuses_pool_within_7_days` (second run asks no `user/` keys), `test_refresh_reads_recent_weeks_only`, `test_refresh_keeps_trades_when_week_fails`, `test_season_turning_complete_reads_all_weeks`, `test_lists_weighted_median_and_families`, `test_reprice_now_writes_players_and_picks`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_crawler -v` → FAIL.
- [ ] **Step 3: Implement** `rebuild/crawler.py` (stdlib only; no network imports — hosts supply I/O).
- [ ] **Step 4: Run** all Python tests → PASS.
- [ ] **Step 5: Commit** `feat: async market crawl core`.

### Task 3: Laptop backfill

**Files:**
- Create: `web/scripts/backfill_market.py`
- Test: `tests/test_backfill.py`

**Interfaces:**
- Consumes: Task 2.
- Produces: `python3 web/scripts/backfill_market.py --seeds <id,id> --site <url> [--db out/market.sqlite] [--sql out/market.sql]`; `backfill_market.dump_inserts(conn) -> Iterator[str]` (INSERT statements only, for `wrangler d1 execute --file`); urllib I/O with ≤ 900 calls/minute, 8 concurrent, retries like `web/src/data/sleeper.ts` (3 tries, 404 → None).

- [ ] **Step 1: Write failing test** `test_dump_inserts_round_trips` (fill a sqlite db via Task 2 FakeIO, dump, load the dump into a fresh schema db → same rows).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: market backfill script`.
- [ ] **Step 6 (operational, after Task 4 creates the databases):** run with the seed from `cache/leagues` (current season), load `out/market.sql` into staging and production D1 with `wrangler d1 execute <db> --remote --file out/market.sql`. Not committed.

### Task 4: Site Worker API

**Files:**
- Create: `web/src/api/worker.ts`, `web/src/api/queries.ts`, `web/src/api/api.test.ts`
- Modify: `web/wrangler.jsonc` (`main`, `assets.binding: "ASSETS"`, `assets.run_worker_first: ["/api/*"]`, `d1_databases` per env, `migrations_dir: "migrations"`), `web/tsconfig.json` if needed.

**Interfaces:**
- Produces (all GET, JSON, `Cache-Control: max-age=300`; 400 on bad params):
  - `/api/trades?family=&scope=format|all&players=a,b&season=&before=<created>:<tid>&limit=50` → `{trades: ApiTrade[], next: string | null}`; `ApiTrade = {id, date, season, week, label, sides: {side: "A"|"B"|…, faab: number, gets: ({kind:"player", pid, name, pos, then, now} | {kind:"pick", season, round, then, now})[]}[]}`; `now` from `player` / `pick_value` in the trade's own SF/1QB column (null when unknown).
  - `/api/market?family=&scope=` → `{asof: string|null, overrated: Row[], underrated: Row[]}`; `Row = {pid, name, pos, ratio, n, dpNow, fetch}`; `dpNow` in the requester's column (from `family`); rows need n ≥ 5 and |ratio−1| ≥ 0.15; 30 each, largest gap first.
  - `/api/market/player?family=&scope=&pid=` → `{pid, name, pos, dpNow, ratio: number|null, fetch: number|null, n, recent: {date, label, ratio}[]}` (recent 20).
  - `/api/players?q=` → `{pid, name, pos}[]` (≤ 20, name contains q, case-insensitive, q ≥ 2 chars).
  - `handle(request: Request, db: Db): Promise<Response>` where `Db = { all<T>(sql: string, params: unknown[]): Promise<T[]> }`; worker.ts adapts `env.DB` and falls through to `env.ASSETS.fetch` for non-API paths.

- [ ] **Step 1: Write failing tests** (`node:sqlite` `DatabaseSync` loaded with the migration and synthetic rows): `lists format trades newest first with paging`, `filters by any of several players`, `all scope adds other families`, `caps players at 20`, `unknown family gives empty lists`, `market splits overrated and underrated at 15%`, `player lookup with no trades`, `never returns league ids or names` (response JSON has no `lid` and no seeded names).
- [ ] **Step 2: Run** `pnpm test -- api` → FAIL. **Step 3: Implement.** **Step 4: Run** `pnpm test && pnpm typecheck` → PASS.
- [ ] **Step 5: Create D1 databases** `the-rebuild-market-staging` and `the-rebuild-market` (`wrangler d1 create`), put their ids in `web/wrangler.jsonc`, apply migrations remotely to both.
- [ ] **Step 6: Commit** `feat: market query API in the site worker`.

### Task 5: Board data and the API bridge; drop the in-browser scan

**Files:**
- Modify: `rebuild/board.py` (`board_data` adds `"market_family"`), `rebuild/engine.py` (passes it), `web/src/ui/board.ts` (bridge = API client; worker terminated after the report as before PR #9), `rebuild/web_api.py` (drop `market_plan`, `market_player`), `rebuild/market.py` (keep scan + pricing only).
- Create: `web/src/ui/market-api.ts`, `web/src/ui/market-api.test.ts`
- Delete: `web/src/report/market.ts`, `web/src/report/market.test.ts`, `web/src/ui/market-bridge.test.ts`; market messages in `protocol.ts`, `client.ts`, `worker.ts`, `python.ts` and their tests; `perMinute` in `sleeper.ts` if nothing else uses it.

**Interfaces:**
- Produces: `marketApi(fetchFn: typeof fetch, family: string): MarketApi` with `trades(q: {scope, players: string[], season: string | null, before: string | null})`, `lists(scope)`, `player(pid, scope)`, `players(q)` — each resolves the API JSON or rejects with a readable message ("The trade market is not available right now.").

- [ ] **Step 1: Failing tests:** `market-api.test.ts` (builds URLs with encoded params, rejects on non-200), `start-board.test.ts` (`__MARKET__` set and worker terminated after success), Python `test_board_data_has_market_family`.
- [ ] **Step 2–4:** run → FAIL, implement and delete, run all web + Python tests → PASS.
- [ ] **Step 5: Commit** `refactor: the board reads the shared market API`.

### Task 6: League Trades — player filter and wider scopes

**Files:** Modify `rebuild/templates/board.js`, `rebuild/templates/board.css`. Test: `web/src/ui/history-view.test.ts` (replaces market-view tests for trade lists).

Behavior: Player chips (search: rostered players immediately, `/api/players` after 2 chars; datalist; max 20; × removes); filter = any chip. Scope buttons "This league" / "Same-format leagues" / "All leagues". League scope filters locally by asset `id`. Wider scopes call `trades()`; drop ids already in the own league; merge own matching trades by date; "Load more" uses `next`. Other-league cards: date, label, Side A/B gets with then → now, FAAB note, no names.

- [ ] **Step 1: Failing tests:** `adds and removes player chips`, `league scope filters by any chip`, `same-format scope asks the API with chips and season`, `drops API trades already in the league`, `load more appends the next page`, `other league cards show only the format label` (hostile name escaped).
- [ ] **Step 2–4:** FAIL → implement → PASS (`pnpm test`, `node --test tests/board_weights.test.js`).
- [ ] **Step 5: Commit** `feat: League Trades player filter and wider scopes`.

### Task 7: Player market — Overrated / Underrated

**Files:** Modify `rebuild/templates/board.js`, `board.css`. Test: `web/src/ui/market-view.test.ts` (rewritten).

Behavior: scope switch (Same-format default / All leagues); two tables: player, pos, DP now, fetches, gap %, n, tag (on my roster → "yours, sell" in Overrated; on another roster → that team's name in Underrated); empty state for no rows offers All leagues; single-player search with headline (no trade list), "Only N trades: a rough read" when n < 5 (fix PR #9's "Only 1 trades").

- [ ] **Step 1: Failing tests:** `renders both lists with tags`, `empty format lists offer all leagues`, `scope switch asks lists("all")`, `single player headline`, `one trade reads singular`, hostile name escaped.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `feat: Player market overrated and underrated lists`.

### Task 8: Crawler Worker, deploy, docs

**Files:**
- Create: `crawler/wrangler.jsonc` (Python Worker `the-rebuild-crawl`; flags `python_workers`, `python_workflows`; workflow `market-crawl` class `MarketCrawl`; D1 binding `DB` per env; `vars.SITE`; `limits.subrequests: 50000`; staging `triggers.crons: ["23 7 * * *"]`, production none), `crawler/src/entry.py`, `crawler/src/d1io.py`, `crawler/build.py` (copies the engine modules `crawler.py` needs into `crawler/src/rebuild/`, git-ignored), `tests/test_d1io.py`.
- Modify: `.github/workflows/deploy.yml` (apply D1 migrations, build + deploy the crawler), `.gitignore`, `docs/DESIGN.md`, `README.md`.

**Interfaces:**
- `d1io.D1IO(env, site)` implements Task 2's protocol: Workers `fetch` with User-Agent as `rebuild/sleeper.py`, ≤ 300 calls/minute, 404 → None; `all`/`run` via `env.DB.prepare(sql).bind(*params)` with `None` → JS `null` (`d1io.to_d1(value)` is pure and unit-tested), `run` batches ≤ 50 statements with `env.DB.batch`.
- `MarketCrawl.run`: steps `refresh`, `discover <n> <scope>` per seed (when `kv` `discovered_at` older than 7 days), `prices now`, `lists`; seeds from `env.SEEDS`. `Default.scheduled` creates an instance.

- [ ] **Step 1: Failing test** `tests/test_d1io.py::test_to_d1_maps_none_and_bools` (pure helper with a stub `null`).
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5:** Deploy crawler to staging (`wrangler deploy --env staging` in `crawler/`), set `SEEDS` secret, trigger once (`wrangler workflows trigger`), confirm in D1 that `kv.lists_at` updated and an instance completed.
- [ ] **Step 6:** Docs: DESIGN "Player market" rewritten for the shared market; README item updated.
- [ ] **Step 7: Commit** `feat: daily market crawl on Cloudflare`, push, run the staging deploy, verify `/api/market` answers on staging.
