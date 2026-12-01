import { describe, expect, it } from "vitest";
import { MARKET_DOWN, marketApi } from "./market-api";

const FAM = "12|sf|0.5|no|dyn";

function recorder(status = 200, body: unknown = { ok: 1 }) {
  const urls: string[] = [];
  const fetchFn = (async (url: string) => (urls.push(url), new Response(JSON.stringify(body), { status }))) as unknown as typeof fetch;
  return { urls, api: marketApi(fetchFn, FAM) };
}

describe("marketApi", () => {
  it("builds each URL with encoded parameters", async () => {
    const r = recorder();
    await r.api.trades({ scope: "format", players: ["1001", "1002"], season: "2025", before: "17:T 1" });
    await r.api.trades({ scope: "all", players: [], season: null, before: null });
    await r.api.lists("all");
    await r.api.player("1001", "format");
    await r.api.players("o'neil");
    const f = encodeURIComponent(FAM);
    expect(r.urls).toEqual([
      `/api/trades?family=${f}&scope=format&players=1001%2C1002&season=2025&before=17%3AT+1`,
      `/api/trades?family=${f}&scope=all`,
      `/api/market?family=${f}&scope=all`,
      `/api/market/player?family=${f}&scope=format&pid=1001`,
      `/api/players?q=o%27neil`,
    ]);
  });

  it("resolves the JSON", async () => {
    expect(await recorder(200, { overrated: [] }).api.lists("format")).toEqual({ overrated: [] });
  });

  it("rejects with a readable message when the API fails", async () => {
    await expect(recorder(500, { error: "x" }).api.lists("format")).rejects.toThrow(MARKET_DOWN);
    const down = marketApi((async () => { throw new TypeError("network"); }) as unknown as typeof fetch, FAM);
    await expect(down.players("bix")).rejects.toThrow(MARKET_DOWN);
  });
});
