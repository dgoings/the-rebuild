import { expect, test } from "vitest";
import { createHandler, type EngineRequest, type EngineResponse, type MarketRunner, type Runner } from "./protocol";
import type { MarketProgress } from "../report/market";
import { ReportError, type RunResult } from "../report/run";

const report = (team: string): RunResult => ({ league_id: "L1", roster_id: 3, summary: { team }, board_data: {}, brief: team, notices: [] });

const replies = async (run: Runner, req: EngineRequest) => {
  const out: EngineResponse[] = [];
  await createHandler(run)(req, (res) => out.push(res));
  return out;
};

const unused: Runner = async () => {
  throw new Error("not called");
};

test("ping answers pong with the engine name", async () => {
  expect(await replies(unused, { id: 7, type: "ping" })).toEqual([{ id: 7, type: "pong", engine: "placeholder" }]);
});

test("an unknown message type gets an error reply", async () => {
  expect(await replies(unused, { id: 8, type: "nope" } as never)).toEqual([
    { id: 8, type: "error", message: "unknown message type: nope" },
  ]);
});

test("a report request posts its progress lines in order, then the report", async () => {
  const seen: unknown[] = [];
  const run: Runner = async (req, onProgress) => {
    seen.push(req);
    onProgress("pulling league");
    onProgress("grading");
    return report(req.team);
  };
  const out = await replies(run, { id: 3, type: "report", leagueId: "L1", team: "Team 3", fresh: true });
  expect(seen).toEqual([{ leagueId: "L1", team: "Team 3", fresh: true }]);
  expect(out).toEqual([
    { id: 3, type: "progress", line: "pulling league" },
    { id: 3, type: "progress", line: "grading" },
    { id: 3, type: "report", report: report("Team 3") },
  ]);
});

test("a report carries the runner's notices to the page", async () => {
  const noted = { ...report("Team 3"), notices: ["Trade history could not be loaded this time."] };
  expect(await replies(async () => noted, { id: 6, type: "report", leagueId: "L1", team: "Team 3" })).toEqual([
    { id: 6, type: "report", report: noted },
  ]);
});

test("a failed report posts one error carrying the kind", async () => {
  const run: Runner = async (_req, onProgress) => {
    onProgress("pulling league");
    throw new ReportError("team", "No team matches");
  };
  expect(await replies(run, { id: 4, type: "report", leagueId: "L1", team: "x" })).toEqual([
    { id: 4, type: "progress", line: "pulling league" },
    { id: 4, type: "error", message: "No team matches", kind: "team" },
  ]);
});

test("an unexpected failure posts an error without a kind", async () => {
  const run: Runner = async () => {
    throw new Error("boom");
  };
  expect(await replies(run, { id: 5, type: "report", leagueId: "L1", team: "x" })).toEqual([
    { id: 5, type: "error", message: "boom" },
  ]);
});

const progressOf = (n: number): MarketProgress => ({ found: n, target: 150, seasonsDone: 0, seasonsTotal: 0, phase: "discover" });
const marketResult = { pid: "1001", name: "Player Bix", pos: "RB", dpNow: 5000, fetch: 5500, gapPct: 10, n: 1, few: true, skipped: 0, partial: false, leagues: 2, rows: [] };

test("market-scan posts progress then market-scanned", async () => {
  const market: MarketRunner = {
    scan: async (req, onProgress) => {
      expect(req).toEqual({ leagueId: "L1", scope: "format", years: 2 });
      onProgress(progressOf(1));
      return progressOf(2);
    },
    player: async () => marketResult,
  };
  const out: EngineResponse[] = [];
  await createHandler(unused, market)({ id: 4, type: "market-scan", leagueId: "L1", scope: "format", years: 2 }, (r) => out.push(r));
  expect(out).toEqual([
    { id: 4, type: "market-progress", progress: progressOf(1) },
    { id: 4, type: "market-scanned", progress: progressOf(2) },
  ]);
});

test("market-player answers once", async () => {
  const seen: unknown[] = [];
  const market: MarketRunner = { scan: async () => progressOf(0), player: async (req) => (seen.push(req), marketResult) };
  const out: EngineResponse[] = [];
  await createHandler(unused, market)({ id: 5, type: "market-player", leagueId: "L1", playerId: "1001", scope: "all", years: 5 }, (r) => out.push(r));
  expect(seen).toEqual([{ leagueId: "L1", playerId: "1001", scope: "all", years: 5 }]);
  expect(out).toEqual([{ id: 5, type: "market-player", result: marketResult }]);
});

test("a market failure is an error reply", async () => {
  const market: MarketRunner = { scan: async () => Promise.reject(new Error("boom")), player: async () => Promise.reject(new Error("no")) };
  const out: EngineResponse[] = [];
  const handle = createHandler(unused, market);
  await handle({ id: 6, type: "market-scan", leagueId: "L1", scope: "format", years: 2 }, (r) => out.push(r));
  await handle({ id: 7, type: "market-player", leagueId: "L1", playerId: "1", scope: "format", years: 2 }, (r) => out.push(r));
  expect(out).toEqual([{ id: 6, type: "error", message: "boom" }, { id: 7, type: "error", message: "no" }]);
});

test("market messages without a market runner are an error reply", async () => {
  expect(await replies(unused, { id: 9, type: "market-player", leagueId: "L1", playerId: "1", scope: "format", years: 2 })).toEqual([
    { id: 9, type: "error", message: "the player market is not available here" },
  ]);
});

test("a report runs ahead of a running scan", async () => {
  const order: string[] = [];
  let finishReport!: () => void;
  const run: Runner = async () => {
    order.push("report start");
    await new Promise<void>((r) => (finishReport = r));
    order.push("report done");
    return report("Team 3");
  };
  const market: MarketRunner = {
    scan: async (_req, _onProgress, gate) => {
      for (let round = 1; round <= 2; round++) {
        await gate();
        order.push(`scan round ${round}`);
        await new Promise((r) => setTimeout(r, 0));
      }
      return progressOf(2);
    },
    player: async () => marketResult,
  };
  const handle = createHandler(run, market);
  const post = () => {};
  const scanning = handle({ id: 1, type: "market-scan", leagueId: "L1", scope: "format", years: 2 }, post);
  await Promise.resolve();
  const reporting = handle({ id: 2, type: "report", leagueId: "L1", team: "Team 3" }, post);
  await new Promise((r) => setTimeout(r, 5));
  expect(order).toEqual(["scan round 1", "report start"]);
  finishReport();
  await Promise.all([scanning, reporting]);
  expect(order).toEqual(["scan round 1", "report start", "report done", "scan round 2"]);
});
