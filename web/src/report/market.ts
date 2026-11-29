// The player market in the browser: runs the scan Python plans (rebuild/market.py) and answers player lookups.
// No league logic here: Python names the keys it lacks, this fetches or reads them and hands them back. Keys under
// market/ are this module's own store entries; a key tried and found absent is answered with the text "null".
import { snapshotCsv, staticText, valuesCsv } from "../data/feeds";
import { createSleeper, SleeperError } from "../data/sleeper";
import type { Store } from "../data/store";
import type { Lookup, MarketScope, PyMarketProgress, PyMarketResult } from "../engine/python";
import { forgiving, type Deps } from "./run";

export const SCAN_PER_MINUTE = 900;
export const POOL_TTL_MS = 7 * 24 * 60 * 60 * 1000;
export const SEASON_TTL_MS = 30 * 60 * 1000;
export const YEARS_DEFAULT = 2;
export const YEARS_OLDER = 5;

export type MarketScanRequest = { leagueId: string; scope: MarketScope; years: number };
export type MarketPlayerRequest = MarketScanRequest & { playerId: string };
export type MarketProgress = { found: number; target: number; seasonsDone: number; seasonsTotal: number; phase: string };
export type MarketRow = { date: string; where: string; got: string[]; gave: string[]; ratio: number; weight: number };
export type MarketResult = {
  pid: string;
  name: string;
  pos: string;
  dpNow: number;
  fetch: number | null;
  gapPct: number | null;
  n: number;
  few: boolean;
  skipped: number;
  partial: boolean;
  leagues: number;
  rows: MarketRow[];
};

type Held = { text: string; stored: string; status?: string; week?: number | null };
const NULL = "null";

export const toProgress = (p: PyMarketProgress): MarketProgress => ({
  found: p.found,
  target: p.target,
  seasonsDone: p.seasons_done,
  seasonsTotal: p.seasons_total,
  phase: p.phase,
});
const toResult = (r: PyMarketResult): MarketResult => ({
  pid: r.pid,
  name: r.name,
  pos: r.pos,
  dpNow: r.dp_now,
  fetch: r.fetch,
  gapPct: r.gap_pct,
  n: r.n,
  few: r.few,
  skipped: r.skipped,
  partial: r.partial,
  leagues: r.leagues,
  rows: r.rows,
});

/** The store key a market/ lookup key is kept under. Season lists are kept per window, since a 5-year scan sees more
 * seasons than a 2-year one; everything else is per league. */
function storeKey(key: string, leagueId: string, years: number): string {
  const [, kind, id] = key.split("/");
  if (kind === "season") return `market:season:${id}`;
  if (kind === "seasons") return `market:seasons:${leagueId}:${id}:${years}`;
  return `market:${kind}:${leagueId}:${id}`;
}

const valid = (h: unknown): h is Held =>
  typeof h === "object" && h !== null && typeof (h as Held).text === "string" && typeof (h as Held).stored === "string";
const age = (h: Held, now: Date) => now.getTime() - Date.parse(h.stored);

/** A market/ key from the store, or "null". For the scan, a pool is good for 7 days and a season that is not complete
 * for 30 minutes within the same NFL week (as collect.ts treats seasons); a player lookup reads whatever is held. */
async function fromStore(
  store: Store,
  key: string,
  req: MarketScanRequest,
  now: Date,
  scan: { week: number | null } | null,
): Promise<string> {
  const kind = key.split("/")[1];
  const windows = kind === "seasons" && req.years < YEARS_OLDER ? [req.years, YEARS_OLDER] : [req.years];
  for (const years of windows) {
    const held = await store.get<Held>(storeKey(key, req.leagueId, years));
    if (!valid(held)) continue;
    if (scan && kind === "pool") {
      const a = age(held, now);
      if (!(a >= 0 && a < POOL_TTL_MS)) continue;
    }
    if (scan && kind === "season" && held.status !== "complete") {
      const a = age(held, now);
      if (!(a >= 0 && a < SEASON_TTL_MS && held.week === scan.week)) continue;
    }
    return held.text;
  }
  return NULL;
}

/** Runs the scan for `req` to the end, storing as it goes, and resolves with the last progress. Before each round it
 * awaits `gate`, which is how a report gets ahead of a running scan. A key that cannot be fetched counts as absent. */
export async function runMarketScan(
  req: MarketScanRequest,
  deps: Deps & { gate?: () => Promise<void> },
  onProgress: (p: MarketProgress) => void,
): Promise<MarketProgress> {
  const store = forgiving(deps.store);
  const api = createSleeper({ fetch: deps.fetch, sleep: deps.sleep, perMinute: SCAN_PER_MINUTE });
  const stateText = await api.text("state/nfl").catch(() => null);
  const state = ((stateText === null ? null : JSON.parse(stateText)) ?? {}) as { week?: unknown; season?: unknown };
  const week = Number(state.week) || null;
  const season = Number(state.season) || deps.now().getFullYear();
  const engine = await deps.engine();
  const texts = new Map<string, string>();
  const lookup: Lookup = (key) => texts.get(key);

  for (;;) {
    await deps.gate?.();
    const step = engine.marketPlan(lookup, { ...req, season });
    const now = deps.now();
    for (const [lid, rec] of Object.entries(step.reduced)) {
      const text = JSON.stringify(rec);
      await store.set(storeKey(`market/season/${lid}`, req.leagueId, req.years), { text, stored: now.toISOString(), status: rec.status, week });
      texts.set(`market/season/${lid}`, text);
      for (const k of [...texts.keys()]) if (k.startsWith(`league/${lid}/transactions/`)) texts.delete(k);
    }
    for (const [key, value] of Object.entries(step.store)) {
      const text = JSON.stringify(value);
      await store.set(storeKey(key, req.leagueId, req.years), { text, stored: now.toISOString() });
      texts.set(key, text);
    }
    // With the pool stored, discovery's responses are never read again: let them go.
    if (Object.keys(step.store).some((k) => k.startsWith("market/pool/")))
      for (const k of [...texts.keys()]) if (k.startsWith("user/") || /^league\/[^/]+\/users$/.test(k)) texts.delete(k);
    const progress = toProgress(step.progress);
    onProgress(progress);
    if (step.done) return progress;
    await Promise.all(
      step.missing.map(async (key) => {
        let text: string;
        if (key.startsWith("market/")) text = await fromStore(store, key, req, now, { week });
        else text = (await api.text(key).catch((e) => (e instanceof SleeperError ? null : Promise.reject(e)))) ?? NULL;
        texts.set(key, text);
      }),
    );
  }
}

/** What one player fetches this week, from whatever the scans have stored so far. */
export async function marketPlayer(req: MarketPlayerRequest, deps: Deps): Promise<MarketResult> {
  const store = forgiving(deps.store);
  const dataBase = deps.dataBase ?? "/data/";
  const api = createSleeper({ fetch: deps.fetch, sleep: deps.sleep });
  const now = deps.now();
  const texts = new Map<string, string>();
  const orNull = (p: Promise<string | null>) => p.then((t) => t ?? NULL, () => NULL);
  const [own, players, values, index, engine] = await Promise.all([
    orNull(api.text(`league/${req.leagueId}`)),
    orNull(staticText(deps.fetch, `${dataBase}players.json`)),
    orNull(valuesCsv(deps.fetch, store, now)),
    orNull(staticText(deps.fetch, `${dataBase}snapshot_index.json`)),
    deps.engine(),
  ]);
  texts.set(`league/${req.leagueId}`, own);
  texts.set("players", players);
  texts.set("values_csv", values);
  texts.set("snapshot_index", index);
  const lookup: Lookup = (key) => texts.get(key);

  // Each round resolves what Python still lacks; a round that names nothing new would never finish.
  for (;;) {
    const reply = engine.marketPlayer(lookup, { ...req, now: now.toISOString() });
    if (!("missing" in reply)) {
      if (reply.ok) return toResult(reply.result);
      throw new Error(reply.message);
    }
    const fresh = reply.missing.filter((key) => !texts.has(key));
    if (!fresh.length) break;
    await Promise.all(
      fresh.map(async (key) => {
        let text: string;
        if (key.startsWith("market/")) text = await fromStore(store, key, req, now, null);
        else if (key.startsWith("snapshot/")) text = await orNull(snapshotCsv(deps.fetch, store, key.slice("snapshot/".length)));
        else text = await orNull(api.text(key));
        texts.set(key, text);
      }),
    );
  }
  throw new Error("The player lookup did not finish.");
}
