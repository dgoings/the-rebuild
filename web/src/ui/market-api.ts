// What board.js reads as window.__MARKET__: the shared trade market's API (src/api/queries.ts) for the board's own
// format family. Each call resolves the API's JSON or rejects with MARKET_DOWN.
import type { ApiTrade, MarketRow, PlayerMarket } from "../api/queries";

export type MarketScope = "format" | "all";
export type TradesQuery = { scope: MarketScope; players: string[]; season: string | null; before: string | null };
export type MarketApi = {
  trades(q: TradesQuery): Promise<{ trades: ApiTrade[]; next: string | null }>;
  lists(scope: MarketScope): Promise<{ asof: string | null; overrated: MarketRow[]; underrated: MarketRow[] }>;
  player(pid: string, scope: MarketScope): Promise<PlayerMarket>;
  players(q: string): Promise<{ pid: string; name: string; pos: string }[]>;
};

export const MARKET_DOWN = "The trade market is not available right now.";

export function marketApi(fetchFn: typeof fetch, family: string): MarketApi {
  const get = async <T>(path: string, params: Record<string, string | null>): Promise<T> => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
    let res: Response;
    try {
      res = await fetchFn(`${path}?${q}`);
    } catch {
      throw new Error(MARKET_DOWN);
    }
    if (!res.ok) throw new Error(MARKET_DOWN);
    return (await res.json()) as T;
  };
  return {
    trades: (t) => get("/api/trades", { family, scope: t.scope, players: t.players.join(","), season: t.season, before: t.before }),
    lists: (scope) => get("/api/market", { family, scope }),
    player: (pid, scope) => get("/api/market/player", { family, scope, pid }),
    players: (q) => get("/api/players", { q }),
  };
}
