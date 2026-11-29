import { describe, expect, it } from "vitest";
import type { EngineClient } from "../engine/client";
import { marketBridge } from "./board";

const progress = { found: 1, target: 150, seasonsDone: 1, seasonsTotal: 1, phase: "trades" };

describe("marketBridge", () => {
  it("a scan of all leagues first scans the format leagues at the same window", async () => {
    const scans: unknown[] = [];
    const engine = { marketScan: async (req: unknown) => (scans.push(req), progress), marketPlayer: async () => ({}) } as unknown as EngineClient;
    const bridge = marketBridge(engine, "42");
    await bridge.scan("all", 5);
    expect(scans).toEqual([
      { leagueId: "42", scope: "format", years: 5 },
      { leagueId: "42", scope: "all", years: 5 },
    ]);
  });
});
