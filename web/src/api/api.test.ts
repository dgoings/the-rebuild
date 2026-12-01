import { readFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { describe, expect, it } from "vitest";
import { webRoot } from "../testing/fixture";
import { handle, type Db } from "./queries";

const SF = "12|sf|0.5|no|dyn";
const ONE = "10|1qb|1|no|dyn";
const HOSTILE = `<img src=x onerror="window.__xss=1">`;
const DAY = 86_400_000;
const NOW = Date.UTC(2026, 10, 20, 12);

/** A small synthetic market: league A (SF family), B (1QB family), C (SF family, best ball). */
function makeDb(): Db {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(join(webRoot, "migrations", "0001_market.sql"), "utf8"));
  const ls = db.prepare("INSERT INTO league_season VALUES (?, 2026, 'in_season', NULL, 'SEED', ?, 1, ?, ?, ?, ?, '')");
  ls.run("LIDA", SF, 0, 1, 12, "12T SF 0.5PPR");
  ls.run("LIDB", ONE, 0, 0, 10, "10T 1QB PPR");
  ls.run("LIDC", SF, 1, 1, 12, "12T SF 0.5PPR");
  const tr = db.prepare("INSERT INTO trade VALUES (?, ?, 2026, ?, ?, 1)");
  const pc = db.prepare("INSERT INTO piece VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)");
  const sd = db.prepare("INSERT INTO side VALUES (?, ?, ?)");
  // t1..t60 in league A: 1001 for 1002, one a day
  for (let k = 1; k <= 60; k++) {
    tr.run(`t${k}`, "LIDA", 3, NOW - k * DAY);
    sd.run(`t${k}`, "1", 0);
    sd.run(`t${k}`, "2", 0);
    pc.run(`t${k}`, "1", 0, "2", "p", "1001", null, null, 5000);
    pc.run(`t${k}`, "2", 0, "1", "p", "1002", null, null, 4000);
  }
  tr.run("b1", "LIDB", 4, NOW - 2 * DAY);
  sd.run("b1", "1", 5);
  sd.run("b1", "2", 0);
  pc.run("b1", "1", 0, "2", "p", "1003", null, null, 3000);
  pc.run("b1", "2", 0, "1", "pk", null, 2027, 1, 2800);
  tr.run("c1", "LIDC", 5, NOW - 1 * DAY);
  sd.run("c1", "1", 0);
  pc.run("c1", "1", 0, "2", "p", "1001", null, null, 1);
  const pl = db.prepare("INSERT INTO player VALUES (?, ?, ?, ?, ?)");
  pl.run("1001", "Player Bix", "RB", 6000, 5000);
  pl.run("1002", HOSTILE, "WR", 3000, 2500);
  pl.run("1003", "Player Dap", "QB", 8000, 2000);
  pl.run("1004", "Player Fem", "TE", 1000, 1000);
  pl.run("1005", "Player Gus", "WR", 60, 40);   // worth almost nothing now
  db.prepare("INSERT INTO pick_value VALUES (2027, 1, 10, 0, 2600)").run();
  const ml = db.prepare("INSERT INTO market_list VALUES (?, ?, ?, ?, '2026-11-20T07:00:00Z')");
  ml.run(SF, "1001", 1.3, 9);
  ml.run(SF, "1002", 0.6, 7);
  ml.run(SF, "1003", 1.1, 8);   // within 15%: on no list
  ml.run(SF, "1004", 2.0, 2);   // too few trades
  ml.run(SF, "1005", 2.5, 8);   // a big gap on a player no one rosters: on no list
  ml.run("all", "1001", 1.2, 10);
  db.prepare("INSERT INTO player_price VALUES ('t1', '1001', 1.3, ?)").run(NOW - DAY);
  db.prepare("INSERT INTO player_price VALUES ('b1', '1003', 0.9, ?)").run(NOW - 2 * DAY);
  db.prepare("INSERT INTO kv VALUES ('lists_at', '2026-11-20T07:00:00Z', '')").run();
  return { all: async (sql, params) => db.prepare(sql).all(...(params as never[])) as never };
}

async function get(db: Db, path: string): Promise<{ status: number; body: any }> {
  const res = await handle(new Request(`https://site.test${path}`), db, NOW);
  return { status: res.status, body: await res.json() };
}

describe("/api/trades", () => {
  it("lists format trades newest first with paging", async () => {
    const db = makeDb();
    const a = await get(db, `/api/trades?family=${encodeURIComponent(SF)}&scope=format&limit=50`);
    expect(a.status).toBe(200);
    expect(a.body.trades).toHaveLength(50);
    expect(a.body.trades[0].id).toBe("t1");
    expect(a.body.trades[0].label).toBe("12T SF 0.5PPR");
    expect(a.body.trades[0].sides.map((s: any) => s.side)).toEqual(["A", "B"]);
    expect(a.body.trades[0].sides[0].gets[0]).toEqual({ kind: "player", pid: "1001", name: "Player Bix", pos: "RB", then: 5000, now: 6000 });
    const b = await get(db, `/api/trades?family=${encodeURIComponent(SF)}&scope=format&limit=50&before=${encodeURIComponent(a.body.next)}`);
    expect(b.body.trades.map((t: any) => t.id)).toEqual(Array.from({ length: 10 }, (_, k) => `t${51 + k}`));
    expect(b.body.next).toBeNull();
  });

  it("filters by any of several players", async () => {
    const db = makeDb();
    const r = await get(db, `/api/trades?family=${encodeURIComponent(ONE)}&scope=all&players=1003,9999`);
    expect(r.body.trades.map((t: any) => t.id)).toEqual(["b1"]);
    const pick = r.body.trades[0].sides[1].gets[0];
    expect(pick).toEqual({ kind: "pick", season: 2027, round: 1, then: 2800, now: 2600 });
    expect(r.body.trades[0].sides[0].faab).toBe(5);
    expect(r.body.trades[0].sides[0].gets[0].now).toBe(2000);   // the 1QB column: the trade's own format
  });

  it("all scope adds other families but never best ball", async () => {
    const db = makeDb();
    const fmt = await get(db, `/api/trades?family=${encodeURIComponent(ONE)}&scope=format`);
    expect(fmt.body.trades.map((t: any) => t.id)).toEqual(["b1"]);
    const all = await get(db, `/api/trades?family=${encodeURIComponent(ONE)}&scope=all&limit=3`);
    expect(all.body.trades.map((t: any) => t.id)).toEqual(["t1", "t2", "b1"]);
  });

  it("filters by season", async () => {
    const r = await get(makeDb(), `/api/trades?family=${encodeURIComponent(SF)}&scope=format&season=2025`);
    expect(r.body.trades).toEqual([]);
  });

  it("caps players at 20", async () => {
    const many = Array.from({ length: 21 }, (_, k) => String(k)).join(",");
    const r = await get(makeDb(), `/api/trades?family=${encodeURIComponent(SF)}&scope=format&players=${many}`);
    expect(r.status).toBe(400);
  });

  it("rejects a bad family or scope", async () => {
    expect((await get(makeDb(), `/api/trades?family=x&scope=format`)).status).toBe(400);
    expect((await get(makeDb(), `/api/trades?family=${encodeURIComponent(SF)}&scope=mine`)).status).toBe(400);
  });

  it("never returns league ids", async () => {
    const r = await get(makeDb(), `/api/trades?family=${encodeURIComponent(ONE)}&scope=all&limit=100`);
    const text = JSON.stringify(r.body);
    expect(text).not.toContain("LIDA");
    expect(text).not.toContain("LIDB");
    expect(text).not.toContain("SEED");
  });
});

describe("/api/market", () => {
  it("market splits overrated and underrated at 15%", async () => {
    const r = await get(makeDb(), `/api/market?family=${encodeURIComponent(SF)}&scope=format`);
    expect(r.body.asof).toBe("2026-11-20T07:00:00Z");
    expect(r.body.overrated).toEqual([{ pid: "1001", name: "Player Bix", pos: "RB", ratio: 1.3, n: 9, dpNow: 6000, fetch: 7800 }]);
    expect(r.body.underrated.map((x: any) => x.pid)).toEqual(["1002"]);
  });

  it("all scope reads the all list in the requester's column", async () => {
    const r = await get(makeDb(), `/api/market?family=${encodeURIComponent(ONE)}&scope=all`);
    expect(r.body.overrated).toEqual([{ pid: "1001", name: "Player Bix", pos: "RB", ratio: 1.2, n: 10, dpNow: 5000, fetch: 6000 }]);
  });

  it("unknown family gives empty lists", async () => {
    const r = await get(makeDb(), `/api/market?family=${encodeURIComponent("8|sf|0|no|dyn")}&scope=format`);
    expect(r.status).toBe(200);
    expect(r.body).toMatchObject({ overrated: [], underrated: [] });
  });

  it("player lookup", async () => {
    const r = await get(makeDb(), `/api/market/player?family=${encodeURIComponent(SF)}&scope=format&pid=1001`);
    expect(r.body).toMatchObject({ pid: "1001", name: "Player Bix", dpNow: 6000, ratio: 1.3, fetch: 7800, n: 9 });
    expect(r.body.recent).toEqual([{ date: "2026-11-19", label: "12T SF 0.5PPR", ratio: 1.3 }]);
  });

  it("player lookup with no trades", async () => {
    const r = await get(makeDb(), `/api/market/player?family=${encodeURIComponent(SF)}&scope=format&pid=1003x`);
    expect(r.body).toMatchObject({ pid: "1003x", ratio: null, fetch: null, n: 0, recent: [] });
  });
});

describe("/api/players", () => {
  it("searches names", async () => {
    const r = await get(makeDb(), `/api/players?q=player`);
    expect(r.body.map((p: any) => p.pid)).toEqual(["1003", "1001", "1004", "1005"]);
    expect((await get(makeDb(), `/api/players?q=p`)).body).toEqual([]);
    expect((await get(makeDb(), `/api/players?q=${encodeURIComponent("%")}x`)).body).toEqual([]);
  });

  it("unknown api path is a 404", async () => {
    expect((await get(makeDb(), `/api/nope`)).status).toBe(404);
  });
});
