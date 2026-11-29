import { describe, expect, it } from "vitest";
import { memoryStore, type Store } from "../data/store";
import type { Engine, Lookup } from "../engine/python";
import { marketPlayer, runMarketScan, SCAN_PER_MINUTE } from "./market";
import type { Deps } from "./run";

const NOW = new Date("2026-11-20T12:00:00Z");
const minutes = (n: number) => new Date(NOW.getTime() + n * 60_000);
const SLEEPER = "https://api.sleeper.app/v1/";
const STATE = JSON.stringify({ season: "2026", week: 12 });
const progress = { found: 1, target: 150, seasons_done: 1, seasons_total: 1, phase: "trades" };
const season = (status: string) => ({ lid: "L2", season: 2026, status, fmt: { superflex: true, teams: 12, label: "12T SF 0.5PPR" }, trades: [] });

type Step = (lookup: Lookup) => Record<string, unknown>;

/** An engine whose market scan runs `steps` in turn (the last one repeats), recording every lookup it was given. */
function fakeEngine(steps: Step[], player?: Step) {
  const calls: Lookup[] = [];
  let n = 0;
  const engine = {
    marketPlan: (lookup: Lookup) => {
      calls.push(lookup);
      return steps[Math.min(n++, steps.length - 1)]!(lookup);
    },
    marketPlayer: (lookup: Lookup) => player!(lookup),
  } as unknown as Engine;
  return { engine, calls };
}

function fakeFetch(pages: Record<string, string>, failing: string[] = []) {
  const urls: string[] = [];
  const fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    urls.push(url);
    if (failing.includes(url)) return new Response("x", { status: 500 });
    const body = pages[url];
    return body === undefined ? new Response("no", { status: 404 }) : new Response(body, { status: 200 });
  }) as typeof globalThis.fetch;
  return { fetch, urls };
}

function deps(engine: Engine, fetch: typeof globalThis.fetch, store: Store = memoryStore(), now = NOW): Deps {
  return { fetch, store, engine: async () => engine, now: () => now, sleep: async () => {} };
}

const ask = (...keys: string[]): Step => () => ({ missing: keys, reduced: {}, store: {}, done: false, progress });
const finish = (extra: Record<string, unknown> = {}): Step => () => ({ missing: [], reduced: {}, store: {}, done: true, progress, ...extra });

describe("runMarketScan", () => {
  it("is limited to 900 Sleeper requests a minute", () => {
    expect(SCAN_PER_MINUTE).toBe(900);
  });

  it("scan stores reduced seasons and the pool", async () => {
    const store = memoryStore();
    const seen: string[] = [];
    const { engine } = fakeEngine([
      ask("league/L1", "market/pool/format"),
      (lookup) => {
        seen.push(String(lookup("league/L1")), String(lookup("market/pool/format")));
        return { missing: [], done: true, progress, reduced: { L2: season("complete") },
                 store: { "market/pool/format": { lids: ["L2"] }, "market/seasons/format": { lids: ["L2"], own: [], complete: true } } };
      },
    ]);
    const { fetch } = fakeFetch({ [`${SLEEPER}state/nfl`]: STATE, [`${SLEEPER}league/L1`]: '{"league_id":"L1"}' });
    const lines: unknown[] = [];
    const done = await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fetch, store), (p) => lines.push(p));
    expect(seen).toEqual(['{"league_id":"L1"}', "null"]);
    expect(done).toEqual({ found: 1, target: 150, seasonsDone: 1, seasonsTotal: 1, phase: "trades" });
    expect(lines).toHaveLength(2);
    const held = await store.get<{ text: string; status: string; week: number }>("market:season:L2");
    expect(JSON.parse(held!.text).lid).toBe("L2");
    expect(held!.week).toBe(12);
    expect(held!.status).toBe("complete");
    expect(JSON.parse((await store.get<{ text: string }>("market:pool:L1:format"))!.text)).toEqual({ lids: ["L2"] });
    expect(await store.get("market:seasons:L1:format:2")).toBeTruthy();
  });

  it("a reduced season is answered from memory in the next step", async () => {
    const got: unknown[] = [];
    const { engine } = fakeEngine([
      () => ({ missing: [], done: false, progress, reduced: { L2: season("complete") }, store: {} }),
      (lookup) => {
        got.push(lookup("market/season/L2"));
        return { missing: [], done: true, progress, reduced: {}, store: {} };
      },
    ]);
    await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fakeFetch({ [`${SLEEPER}state/nfl`]: STATE }).fetch), () => {});
    expect(JSON.parse(String(got[0])).lid).toBe("L2");
  });

  it("scan resumes from stored seasons", async () => {
    const store = memoryStore();
    await store.set("market:season:L2", { text: JSON.stringify(season("complete")), stored: minutes(-6000).toISOString(), status: "complete", week: 3 });
    const got: unknown[] = [];
    const { engine } = fakeEngine([ask("market/season/L2"), (lookup) => (got.push(lookup("market/season/L2")), finish()(lookup))]);
    const { fetch, urls } = fakeFetch({ [`${SLEEPER}state/nfl`]: STATE });
    await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fetch, store), () => {});
    expect(JSON.parse(String(got[0])).status).toBe("complete");
    expect(urls).toEqual([`${SLEEPER}state/nfl`]);
  });

  it("a stale current season is fetched again", async () => {
    const store = memoryStore();
    const entry = { text: JSON.stringify(season("in_season")), stored: minutes(-31).toISOString(), status: "in_season", week: 12 };
    await store.set("market:season:L2", entry);
    await store.set("market:season:L3", { ...entry, stored: minutes(-5).toISOString() });
    await store.set("market:season:L4", { ...entry, stored: minutes(-5).toISOString(), week: 11 });
    const got: unknown[] = [];
    const { engine } = fakeEngine([
      ask("market/season/L2", "market/season/L3", "market/season/L4"),
      (lookup) => (got.push(lookup("market/season/L2"), lookup("market/season/L3"), lookup("market/season/L4")), finish()(lookup)),
    ]);
    await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fakeFetch({ [`${SLEEPER}state/nfl`]: STATE }).fetch, store), () => {});
    expect(got[0]).toBe("null");
    expect(JSON.parse(String(got[1])).lid).toBe("L2");
    expect(got[2]).toBe("null");
  });

  it("a pool older than 7 days is found again", async () => {
    const store = memoryStore();
    await store.set("market:pool:L1:format", { text: '{"lids":["L2"]}', stored: minutes(-7 * 24 * 60 - 1).toISOString() });
    await store.set("market:pool:L1:all", { text: '{"lids":["L3"]}', stored: minutes(-60).toISOString() });
    const got: unknown[] = [];
    const { engine } = fakeEngine([
      ask("market/pool/format", "market/pool/all"),
      (lookup) => (got.push(lookup("market/pool/format"), lookup("market/pool/all")), finish()(lookup)),
    ]);
    await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fakeFetch({ [`${SLEEPER}state/nfl`]: STATE }).fetch, store), () => {});
    expect(got).toEqual(["null", '{"lids":["L3"]}']);
  });

  it("scan survives a failing path", async () => {
    const got: unknown[] = [];
    const { engine } = fakeEngine([ask("league/L2/transactions/1"), (lookup) => (got.push(lookup("league/L2/transactions/1")), finish()(lookup))]);
    const { fetch } = fakeFetch({ [`${SLEEPER}state/nfl`]: STATE }, [`${SLEEPER}league/L2/transactions/1`]);
    const done = await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fetch), () => {});
    expect(got).toEqual(["null"]);
    expect(done.phase).toBe("trades");
  });

  it("drops the raw weeks of a reduced season", async () => {
    const got: unknown[] = [];
    const { engine } = fakeEngine([
      ask("league/L2/transactions/1"),
      () => ({ missing: [], done: false, progress, reduced: { L2: season("complete") }, store: {} }),
      (lookup) => (got.push(lookup("league/L2/transactions/1")), finish()(lookup)),
    ]);
    const { fetch } = fakeFetch({ [`${SLEEPER}state/nfl`]: STATE, [`${SLEEPER}league/L2/transactions/1`]: "[]" });
    await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fetch), () => {});
    expect(got).toEqual([undefined]);
  });

  it("forgets discovery responses once the pool is stored", async () => {
    const got: unknown[] = [];
    const { engine } = fakeEngine([
      ask("user/U1/leagues/nfl/2026", "league/L2/users", "league/L2"),
      () => ({ missing: [], done: false, progress, reduced: {}, store: { "market/pool/format": { lids: ["L2"] } } }),
      (lookup) => (got.push(lookup("user/U1/leagues/nfl/2026"), lookup("league/L2/users"), lookup("league/L2")), finish()(lookup)),
    ]);
    const { fetch } = fakeFetch({ [`${SLEEPER}state/nfl`]: STATE, [`${SLEEPER}user/U1/leagues/nfl/2026`]: "[]", [`${SLEEPER}league/L2/users`]: "[]", [`${SLEEPER}league/L2`]: "{}" });
    await runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, deps(engine, fetch), () => {});
    expect(got).toEqual([undefined, undefined, "{}"]);
  });

  it("gate pauses between rounds", async () => {
    let release!: () => void;
    let gated = 0;
    const gate = () => {
      gated++;
      return gated === 2 ? new Promise<void>((r) => (release = r)) : Promise.resolve();
    };
    const { engine, calls } = fakeEngine([ask("league/L1"), finish()]);
    const { fetch } = fakeFetch({ [`${SLEEPER}state/nfl`]: STATE });
    const running = runMarketScan({ leagueId: "L1", scope: "format", years: 2 }, { ...deps(engine, fetch), gate }, () => {});
    await new Promise((r) => setTimeout(r, 20));
    expect(calls).toHaveLength(1);
    release();
    await running;
    expect(calls).toHaveLength(2);
  });
});

describe("marketPlayer", () => {
  const result = { pid: "1001", name: "Player Bix", pos: "RB", dp_now: 5000, fetch: 5500, gap_pct: 10, n: 1, few: true, skipped: 0,
                   partial: true, leagues: 3, rows: [{ date: "2026-11-02", where: "12T SF 0.5PPR", got: ["Player Bix"], gave: ["Player Cod"], ratio: 1.1, weight: 0.9 }] };
  const pages = {
    [`${SLEEPER}league/L1`]: '{"league_id":"L1"}',
    "/data/players.json": "{}",
    "/data/snapshot_index.json": "[]",
    "https://raw.githubusercontent.com/dynastyprocess/data/master/files/values.csv": "player,pos\n",
    "https://raw.githubusercontent.com/dynastyprocess/data/5a0/files/values.csv": "player,pos\nPlayer Bix,RB\n",
  };

  it("player answers from a partial market", async () => {
    const asked: unknown[] = [];
    const store = memoryStore();
    await store.set("market:seasons:L1:format:5", { text: '{"lids":["L2"],"own":[],"complete":false}', stored: NOW.toISOString() });
    const { engine } = fakeEngine([], (lookup) => {
      if (lookup("snapshot/5a0") === undefined || lookup("market/seasons/format") === undefined) return { missing: ["snapshot/5a0", "market/seasons/format", "market/season/L9"] };
      asked.push(lookup("snapshot/5a0"), lookup("market/seasons/format"), lookup("market/season/L9"), lookup("players"), lookup("league/L1"));
      return { ok: true, result };
    });
    const r = await marketPlayer({ leagueId: "L1", playerId: "1001", scope: "format", years: 2 }, deps(engine, fakeFetch(pages).fetch, store));
    expect(r).toEqual({ pid: "1001", name: "Player Bix", pos: "RB", dpNow: 5000, fetch: 5500, gapPct: 10, n: 1, few: true, skipped: 0,
                        partial: true, leagues: 3, rows: result.rows });
    // a two-year lookup reads the five-year season list when that is all there is
    expect(asked).toEqual(["player,pos\nPlayer Bix,RB\n", '{"lids":["L2"],"own":[],"complete":false}', "null", "{}", '{"league_id":"L1"}']);
  });

  it("keeps asking while each round names new keys", async () => {
    let round = 0;
    const { engine } = fakeEngine([], (lookup) => {
      if (round < 12 && lookup(`market/season/L${round}`) !== undefined) round++;
      return round < 12 ? { missing: [`market/season/L${round}`] } : { ok: true, result };
    });
    const r = await marketPlayer({ leagueId: "L1", playerId: "1001", scope: "format", years: 2 }, deps(engine, fakeFetch(pages).fetch));
    expect(r.n).toBe(1);
  });

  it("stops when a round asks for nothing new", async () => {
    const { engine } = fakeEngine([], () => ({ missing: ["market/season/L1"] }));
    await expect(marketPlayer({ leagueId: "L1", playerId: "1001", scope: "format", years: 2 }, deps(engine, fakeFetch(pages).fetch)))
      .rejects.toThrow("The player lookup did not finish.");
  });

  it("a failed lookup throws its message", async () => {
    const { engine } = fakeEngine([], () => ({ ok: false, message: "League L1 was not found on Sleeper." }));
    await expect(marketPlayer({ leagueId: "L1", playerId: "1001", scope: "format", years: 2 }, deps(engine, fakeFetch(pages).fetch)))
      .rejects.toThrow("League L1 was not found on Sleeper.");
  });
});
