import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { fixtureLookup, fixtureText, lookup, meta, responses, webRoot } from "../testing/fixture";
import { loadEngine, PYODIDE_VERSION, type BuildResult, type Engine } from "./python";

const expected = (name: string) => fixtureText(join("expected", name));
const snapshotKeys = [...responses.keys()].filter((k) => k.startsWith("snapshot/"));

let tmp: string;
let engine: Engine;
let result: BuildResult;
const lines: string[] = [];
const asked: string[] = [];

beforeAll(async () => {
  tmp = mkdtempSync(join(tmpdir(), "engine-"));
  const zip = join(tmp, "engine.zip");
  execFileSync("python3", [join(webRoot, "scripts", "build_engine.py"), "--out", zip], { cwd: webRoot, stdio: "pipe" });
  engine = await loadEngine({
    indexURL: join(webRoot, "node_modules", "pyodide") + "/",
    bundle: readFileSync(zip),
  });
  const counting = (key: string) => {
    asked.push(key);
    return lookup(key);
  };
  result = engine.build(counting, meta.league_id, meta.team, meta.run_at, (line) => lines.push(line));
}, 120_000);

afterAll(() => {
  if (tmp) rmSync(tmp, { recursive: true, force: true });
});

describe("the engine under Pyodide", () => {
  it("is pinned to the version the site serves", () => {
    expect(PYODIDE_VERSION).toBe("314.0.8");
  });

  it("builds exactly the report the CLI builds", () => {
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.report.summary).toEqual(JSON.parse(expected("summary.json")));
    expect(result.report.board_data).toEqual(JSON.parse(expected("board-data.json")));
    expect(result.report.brief).toBe(expected("brief.md"));
    expect(lines.length).toBeGreaterThan(0);
  });

  it("asks for each response once", () => {
    expect(asked.length).toBeGreaterThan(0);
    expect(new Set(asked).size).toBe(asked.length);
  });

  it("plans the league, its chain and the snapshots to fetch", () => {
    const plan = engine.plan(lookup, meta.league_id);
    expect(plan.found).toBe(true);
    if (!plan.found) return;
    const inputs = JSON.parse(fixtureText("inputs.json"));
    expect(plan.league.name).toBe(inputs.pull.league.name);
    expect(plan.league.week).toBe(inputs.state.week);
    expect(plan.chain).toEqual(inputs.chain);
    expect(plan.snapshot_shas.length).toBeGreaterThan(0);
    expect([...plan.snapshot_shas].sort()).toEqual(Object.keys(inputs.snapshots).sort());
    expect(plan.teams.map((t) => t.name)).toContain(meta.team);
    // the plan needs the index, not the CSVs it names
    const withoutCsvs = engine.plan(fixtureLookup(snapshotKeys), meta.league_id);
    expect(withoutCsvs.found && withoutCsvs.snapshot_shas).toEqual(plan.snapshot_shas);
  });

  it("says when the league does not exist", () => {
    expect(engine.plan(lookup, "L404")).toEqual({ found: false });
    const bad = engine.build(lookup, "L404", meta.team, meta.run_at, () => {});
    expect(bad.ok).toBe(false);
    if (!bad.ok) expect(bad.kind).toBe("league");
  });

  it("names the problem for an unknown team", () => {
    const bad = engine.build(lookup, meta.league_id, "No Such Team", meta.run_at, () => {});
    expect(bad.ok).toBe(false);
    if (!bad.ok) expect(bad.kind).toBe("team");
  });

  it("builds without trade history when the snapshot index is missing", () => {
    const skipped: string[] = [];
    const out = engine.build(fixtureLookup(["snapshot_index"]), meta.league_id, meta.team, meta.run_at, (l) => skipped.push(l));
    expect(out.ok).toBe(true);
    if (!out.ok) return;
    expect(out.report.board_data.trade_history).toBeNull();
    expect(skipped).toContain("trade history skipped: no snapshot index");
  });

  it("treats a lookup answering null as a missing response", () => {
    const nulls = (key: string) => (key === "snapshot_index" ? null : lookup(key));
    const skipped: string[] = [];
    const out = engine.build(nulls, meta.league_id, meta.team, meta.run_at, (l) => skipped.push(l));
    expect(out.ok).toBe(true);
    if (!out.ok) return;
    expect(out.report.board_data.trade_history).toBeNull();
    expect(skipped).toContain("trade history skipped: no snapshot index");
  });

  it("reports a lookup or log that throws as an engine error, and stays usable", () => {
    const throwing = (key: string) => {
      if (key === "values_csv") throw new Error("lookup broke");
      return lookup(key);
    };
    const badLookup = engine.build(throwing, meta.league_id, meta.team, meta.run_at, () => {});
    expect(badLookup.ok).toBe(false);
    if (!badLookup.ok) expect(badLookup).toMatchObject({ kind: "engine", message: expect.stringContaining("lookup broke") });

    const badLog = engine.build(lookup, meta.league_id, meta.team, meta.run_at, () => {
      throw new Error("log broke");
    });
    expect(badLog.ok).toBe(false);
    if (!badLog.ok) expect(badLog).toMatchObject({ kind: "engine", message: expect.stringContaining("log broke") });

    const after = engine.build(lookup, meta.league_id, meta.team, meta.run_at, () => {});
    expect(after.ok).toBe(true);
    if (after.ok) expect(after.report.brief).toBe(expected("brief.md"));
  });

  it("never loads numpy or requests", () => {
    const loaded = engine.loadedModules();
    expect(loaded).toContain("rebuild.web_api");
    expect(loaded).not.toContain("numpy");
    expect(loaded).not.toContain("requests");
  });
});

describe("the player market under Pyodide", () => {
  // tests/market_fixture.py's small world: own league L1, a format pool of L2 and L5, one trade per season
  const world: Record<string, string> = JSON.parse(
    execFileSync("python3", ["-c", "import json; from tests import market_fixture as m; print(json.dumps(m.world()))"], {
      cwd: join(webRoot, ".."),
      encoding: "utf8",
    }),
  );

  it("plans a market scan to the end and prices a player", () => {
    const answered = new Map<string, string>();
    let step;
    for (let n = 0; n < 30; n++) {
      step = engine.marketPlan((k) => answered.get(k), { leagueId: "L1", scope: "format", years: 2, season: 2026 });
      for (const [lid, rec] of Object.entries(step.reduced)) answered.set(`market/season/${lid}`, JSON.stringify(rec));
      for (const [key, value] of Object.entries(step.store)) answered.set(key, JSON.stringify(value));
      if (step.done) break;
      for (const k of step.missing) answered.set(k, world[k] ?? "null");
    }
    expect(step!.done).toBe(true);
    expect(JSON.parse(answered.get("market/pool/format")!).lids).toEqual(["L2", "L5"]);

    const csv = (rows: string) => `player,pos,team,age,draft_year,ecr_1qb,ecr_2qb,ecr_pos,value_1qb,value_2qb,scrape_date,fp_id\n${rows}`;
    const extra: Record<string, string> = {
      players: JSON.stringify({ "1001": { full_name: "Player Bix", position: "RB" }, "1002": { full_name: "Player Cod", position: "WR" } }),
      values_csv: csv("Player Bix,RB,ALP,25,2022,,,,5000,5000,2026-11-20,\n"),
      snapshot_index: JSON.stringify([["2025-01-01T00:00:00Z", "5a000"]]),
      "snapshot/5a000": csv("Player Bix,RB,ALP,25,2022,,,,4000,4000,2025-01-01,\nPlayer Cod,WR,ALP,25,2022,,,,4400,4400,2025-01-01,\n"),
    };
    let reply;
    for (let n = 0; n < 5; n++) {
      reply = engine.marketPlayer((k) => answered.get(k), { leagueId: "L1", playerId: "1001", scope: "format", years: 2, now: "2026-11-20T12:00:00Z" });
      if (!("missing" in reply)) break;
      for (const k of reply.missing) answered.set(k, world[k] ?? extra[k] ?? "null");
    }
    expect(reply).toMatchObject({ ok: true, result: { n: 4, fetch: 5500, gap_pct: 10, partial: false } });
  });
});
