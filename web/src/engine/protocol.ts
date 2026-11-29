// The messages between the page and the engine worker, and how the worker answers them (testable without a Worker).
import type { MarketPlayerRequest, MarketProgress, MarketResult, MarketScanRequest } from "../report/market";
import { ReportError, type RunResult } from "../report/run";

export type ReportRequest = { leagueId: string; team: string; fresh?: boolean };

export type EngineRequest =
  | { id: number; type: "ping" }
  | ({ id: number; type: "report" } & ReportRequest)
  | ({ id: number; type: "market-scan" } & MarketScanRequest)
  | ({ id: number; type: "market-player" } & MarketPlayerRequest);

export type EngineResponse =
  | { id: number; type: "pong"; engine: string }
  | { id: number; type: "progress"; line: string }
  | { id: number; type: "report"; report: RunResult }
  | { id: number; type: "market-progress"; progress: MarketProgress }
  | { id: number; type: "market-scanned"; progress: MarketProgress }
  | { id: number; type: "market-player"; result: MarketResult }
  | { id: number; type: "error"; message: string; kind?: string };

export const ENGINE_NAME = "placeholder";

/** Runs one report (in the worker, `runReport` with the worker's dependencies). */
export type Runner = (req: ReportRequest, onProgress: (line: string) => void) => Promise<RunResult>;

/** Runs the player market (in the worker, report/market.ts). `gate` resolves when no report is running. */
export type MarketRunner = {
  scan(req: MarketScanRequest, onProgress: (p: MarketProgress) => void, gate: () => Promise<void>): Promise<MarketProgress>;
  player(req: MarketPlayerRequest): Promise<MarketResult>;
};

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** Answers each request through `post`: a ping with one pong; a report with its progress lines, then one report or
 * one error. Resolves once the last reply is posted. */
export function createHandler(run: Runner, market?: MarketRunner) {
  // A scan awaits `gate` before each round, so a report never waits on the scan: reports in flight hold it shut.
  let reports = 0;
  let opened: Array<() => void> = [];
  const gate = () => (reports === 0 ? Promise.resolve() : new Promise<void>((resolve) => opened.push(resolve)));
  const reportDone = () => {
    if (--reports === 0) {
      const waiting = opened;
      opened = [];
      waiting.forEach((resolve) => resolve());
    }
  };
  return async (req: EngineRequest, post: (res: EngineResponse) => void): Promise<void> => {
    switch (req.type) {
      case "ping":
        post({ id: req.id, type: "pong", engine: ENGINE_NAME });
        return;
      case "report": {
        const { id, leagueId, team, fresh } = req;
        reports++;
        try {
          const report = await run({ leagueId, team, ...(fresh === undefined ? {} : { fresh }) }, (line) =>
            post({ id, type: "progress", line }),
          );
          post({ id, type: "report", report });
        } catch (e) {
          const message = e instanceof Error ? e.message : String(e);
          post(e instanceof ReportError ? { id, type: "error", message, kind: e.kind } : { id, type: "error", message });
        } finally {
          reportDone();
        }
        return;
      }
      case "market-scan":
      case "market-player": {
        const { id } = req;
        if (!market) {
          post({ id, type: "error", message: "the player market is not available here" });
          return;
        }
        try {
          if (req.type === "market-scan") {
            const { leagueId, scope, years } = req;
            const progress = await market.scan({ leagueId, scope, years }, (p) => post({ id, type: "market-progress", progress: p }), gate);
            post({ id, type: "market-scanned", progress });
          } else {
            const { leagueId, playerId, scope, years } = req;
            post({ id, type: "market-player", result: await market.player({ leagueId, playerId, scope, years }) });
          }
        } catch (e) {
          post({ id, type: "error", message: errorText(e) });
        }
        return;
      }
      default: {
        const unknown = req as { id: number; type: string };
        post({ id: unknown.id, type: "error", message: `unknown message type: ${unknown.type}` });
      }
    }
  };
}
