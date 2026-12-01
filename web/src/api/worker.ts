// The site Worker: /api/* answers from the shared trade market in D1 (see queries.ts); every other path is the static
// site, served by the assets binding exactly as before (wrangler.jsonc sends only /api/* here first).
import { handle, type Db } from "./queries";

type D1Statement = { bind(...values: unknown[]): { all<T>(): Promise<{ results: T[] }> } };
type D1 = { prepare(sql: string): D1Statement };
export type Env = { DB?: D1; ASSETS: { fetch(request: Request): Promise<Response> } };

/** The API's Db over a D1 binding. */
export const d1Db = (d1: D1): Db => ({
  all: async <T>(sql: string, params: unknown[]) => (await d1.prepare(sql).bind(...params).all<T>()).results,
});

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (!url.pathname.startsWith("/api/")) return env.ASSETS.fetch(request);
    if (!env.DB) return Response.json({ error: "The trade market is not set up here." }, { status: 503 });
    return handle(request, d1Db(env.DB));
  },
};
