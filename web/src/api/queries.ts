// The shared trade market's read-only API (docs/superpowers/specs/2026-11-30-shared-trade-market-design.md). Plain
// SQL over the D1 tables in web/migrations; the crawler (rebuild/crawler.py) fills them. League ids, names and user
// ids never leave here: other leagues are named by their format label, sides by letter.

/** The one database call the API needs: rows for a statement with bound parameters. */
export type Db = { all<T = Record<string, unknown>>(sql: string, params: unknown[]): Promise<T[]> };

export const MAX_PLAYERS = 20; // D1 binds at most 100 parameters per statement
export const MIN_TRADES = 5; // FEW_TRADES in rebuild/market.py
export const GAP = 0.15; // a list needs a 15% gap from DynastyProcess either way
export const LIST_ROWS = 30;
export const MIN_PLAYER_VALUE = 500; // MIN_PLAYER_VALUE in rebuild/market.py, applied to today's value: below it a player is roster filler
const LIST_YEARS = 2;
const DAY = 86_400_000;
const FAMILY = /^\d{1,2}\|(sf|1qb)\|\d+(\.\d+)?\|(tep|no)\|(dyn|keep|red)$/;

export type ApiPiece =
  | { kind: "player"; pid: string; name: string; pos: string; then: number | null; now: number | null }
  | { kind: "pick"; season: number; round: number; then: number | null; now: number | null };
export type ApiSide = { side: string; faab: number; gets: ApiPiece[] };
export type ApiTrade = { id: string; date: string; season: number; week: number; label: string; sides: ApiSide[] };
export type MarketRow = { pid: string; name: string; pos: string; ratio: number; n: number; dpNow: number; fetch: number };
export type PlayerMarket = {
  pid: string; name: string; pos: string; dpNow: number; ratio: number | null; fetch: number | null; n: number;
  recent: { date: string; label: string; ratio: number }[];
};

class BadRequest extends Error {}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": status === 200 ? "max-age=300" : "no-store" },
  });

const day = (ms: number) => new Date(ms).toISOString().slice(0, 10);

function family(q: URLSearchParams): { family: string; superflex: boolean } {
  const f = q.get("family") ?? "";
  if (!FAMILY.test(f)) throw new BadRequest("family is missing or malformed");
  return { family: f, superflex: f.split("|")[1] === "sf" };
}

/** The scope's WHERE clause on league_season s, and its parameters. */
function scope(q: URLSearchParams, fam: string): [string, unknown[]] {
  const s = q.get("scope");
  if (s === "format") return ["s.family = ? AND s.best_ball = 0", [fam]];
  if (s === "all") return ["s.dynasty = 1 AND s.best_ball = 0", []];
  throw new BadRequest("scope must be format or all");
}

const marks = (n: number) => Array.from({ length: n }, () => "?").join(",");

async function trades(db: Db, q: URLSearchParams): Promise<{ trades: ApiTrade[]; next: string | null }> {
  const { family: fam } = family(q);
  const [where, params] = scope(q, fam);
  const clauses = [where];
  const players = (q.get("players") ?? "").split(",").map((x) => x.trim()).filter(Boolean);
  if (players.length > MAX_PLAYERS) throw new BadRequest(`at most ${MAX_PLAYERS} players`);
  if (players.length) {
    clauses.push(`t.tid IN (SELECT tid FROM piece WHERE pid IN (${marks(players.length)}))`);
    params.push(...players);
  }
  const season = q.get("season");
  if (season) {
    if (!/^\d{4}$/.test(season)) throw new BadRequest("season must be a year");
    clauses.push("t.season = ?");
    params.push(Number(season));
  }
  const before = q.get("before");
  if (before) {
    const m = /^(\d+):(.+)$/.exec(before);
    if (!m) throw new BadRequest("before is malformed");
    clauses.push("(t.created < ? OR (t.created = ? AND t.tid < ?))");
    params.push(Number(m[1]), Number(m[1]), m[2]);
  }
  const limit = Math.min(100, Math.max(1, Number(q.get("limit") ?? 50) || 50));
  const rows = await db.all<{ tid: string; season: number; week: number; created: number; label: string }>(
    `SELECT t.tid, t.season, t.week, t.created, s.label FROM trade t JOIN league_season s ON s.lid = t.lid
     WHERE ${clauses.join(" AND ")} ORDER BY t.created DESC, t.tid DESC LIMIT ?`,
    [...params, limit + 1],
  );
  const page = rows.slice(0, limit);
  if (!page.length) return { trades: [], next: null };
  const tids = page.map((r) => r.tid);
  const pieces = await db.all<{
    tid: string; side: string; kind: string; pid: string | null; pick_season: number | null; pick_round: number | null;
    value_then: number | null; name: string | null; pos: string | null; now_player: number | null; now_pick: number | null;
  }>(
    `SELECT pc.tid, pc.side, pc.kind, pc.pid, pc.pick_season, pc.pick_round, pc.value_then, pl.name, pl.pos,
       CASE WHEN s.superflex = 1 THEN pl.sf ELSE pl.oneqb END AS now_player, pv.value AS now_pick
     FROM piece pc JOIN trade t ON t.tid = pc.tid JOIN league_season s ON s.lid = t.lid
     LEFT JOIN player pl ON pl.pid = pc.pid
     LEFT JOIN pick_value pv ON pv.season = pc.pick_season AND pv.round = pc.pick_round AND pv.teams = s.teams AND pv.superflex = s.superflex
     WHERE pc.tid IN (${marks(tids.length)}) ORDER BY pc.tid, pc.side, pc.idx`,
    tids,
  );
  const sides = await db.all<{ tid: string; side: string; faab: number }>(
    `SELECT tid, side, faab FROM side WHERE tid IN (${marks(tids.length)})`,
    tids,
  );
  const bySide = new Map<string, Map<string, { faab: number; gets: ApiPiece[] }>>();
  const slot = (tid: string, side: string) => {
    const t = bySide.get(tid) ?? new Map();
    bySide.set(tid, t);
    const s = t.get(side) ?? { faab: 0, gets: [] };
    t.set(side, s);
    return s;
  };
  for (const s of sides) slot(s.tid, s.side).faab = s.faab;
  for (const p of pieces) {
    slot(p.tid, p.side).gets.push(
      p.kind === "p"
        ? { kind: "player", pid: p.pid ?? "", name: p.name ?? `Player ${p.pid}`, pos: p.pos ?? "?", then: p.value_then, now: p.now_player }
        : { kind: "pick", season: p.pick_season ?? 0, round: p.pick_round ?? 0, then: p.value_then, now: p.now_pick },
    );
  }
  const out = page.map((r): ApiTrade => {
    const s = [...(bySide.get(r.tid) ?? new Map()).entries()].sort((a, b) => a[0].localeCompare(b[0], "en", { numeric: true }));
    return {
      id: r.tid, date: day(r.created), season: r.season, week: r.week, label: r.label,
      sides: s.map(([, v], k) => ({ side: String.fromCharCode(65 + k), faab: v.faab, gets: v.gets })),
    };
  });
  const last = page[page.length - 1]!;
  return { trades: out, next: rows.length > limit ? `${last.created}:${last.tid}` : null };
}

const listFamily = (q: URLSearchParams, fam: string) => {
  const s = q.get("scope");
  if (s !== "format" && s !== "all") throw new BadRequest("scope must be format or all");
  return s === "all" ? "all" : fam;
};

async function market(db: Db, q: URLSearchParams) {
  const { family: fam, superflex } = family(q);
  const key = listFamily(q, fam);
  const rows = await db.all<{ pid: string; ratio: number; n: number; name: string; pos: string; sf: number; oneqb: number }>(
    `SELECT m.pid, m.ratio, m.n, p.name, p.pos, p.sf, p.oneqb FROM market_list m JOIN player p ON p.pid = m.pid
     WHERE m.family = ? AND m.n >= ?`,
    [key, MIN_TRADES],
  );
  const asof = (await db.all<{ v: string }>("SELECT v FROM kv WHERE k = 'lists_at'", []))[0]?.v ?? null;
  const all: MarketRow[] = rows
    .map((r) => {
      const dpNow = superflex ? r.sf : r.oneqb;
      return { pid: r.pid, name: r.name, pos: r.pos, ratio: r.ratio, n: r.n, dpNow, fetch: Math.round(dpNow * r.ratio) };
    })
    .filter((r) => r.dpNow >= MIN_PLAYER_VALUE)
    .sort((a, b) => Math.abs(b.ratio - 1) - Math.abs(a.ratio - 1));
  return {
    asof,
    overrated: all.filter((r) => r.ratio >= 1 + GAP).slice(0, LIST_ROWS),
    underrated: all.filter((r) => r.ratio <= 1 - GAP).slice(0, LIST_ROWS),
  };
}

async function marketPlayer(db: Db, q: URLSearchParams, now: number): Promise<PlayerMarket> {
  const { family: fam, superflex } = family(q);
  const key = listFamily(q, fam);
  const pid = q.get("pid") ?? "";
  if (!pid || pid.length > 16) throw new BadRequest("pid is missing");
  const p = (await db.all<{ name: string; pos: string; sf: number; oneqb: number }>("SELECT name, pos, sf, oneqb FROM player WHERE pid = ?", [pid]))[0];
  const m = (await db.all<{ ratio: number; n: number }>("SELECT ratio, n FROM market_list WHERE family = ? AND pid = ?", [key, pid]))[0];
  const [where, params] = scope(q, fam);
  const recent = await db.all<{ ratio: number; created: number; label: string }>(
    `SELECT pp.ratio, pp.created, s.label FROM player_price pp JOIN trade t ON t.tid = pp.tid JOIN league_season s ON s.lid = t.lid
     WHERE pp.pid = ? AND ${where} AND pp.created >= ? ORDER BY pp.created DESC LIMIT 20`,
    [pid, ...params, now - LIST_YEARS * 365.25 * DAY],
  );
  const dpNow = p ? (superflex ? p.sf : p.oneqb) : 0;
  return {
    pid, name: p?.name ?? `Player ${pid}`, pos: p?.pos ?? "?", dpNow,
    ratio: m?.ratio ?? null, fetch: m && dpNow ? Math.round(dpNow * m.ratio) : null, n: m?.n ?? 0,
    recent: recent.map((r) => ({ date: day(r.created), label: r.label, ratio: r.ratio })),
  };
}

async function players(db: Db, q: URLSearchParams) {
  const text = (q.get("q") ?? "").trim();
  if (text.length < 2) return [];
  const like = `%${text.slice(0, 40).replace(/[\\%_]/g, (c) => "\\" + c)}%`;
  return db.all<{ pid: string; name: string; pos: string }>(
    "SELECT pid, name, pos FROM player WHERE name LIKE ? ESCAPE '\\' ORDER BY sf DESC, name LIMIT 20",
    [like],
  );
}

/** Answers one /api/ request. `now` (ms) is for tests. */
export async function handle(request: Request, db: Db, now: number = Date.now()): Promise<Response> {
  if (request.method !== "GET") return json({ error: "GET only" }, 405);
  const url = new URL(request.url);
  const q = url.searchParams;
  try {
    switch (url.pathname) {
      case "/api/trades":
        return json(await trades(db, q));
      case "/api/market":
        return json(await market(db, q));
      case "/api/market/player":
        return json(await marketPlayer(db, q, now));
      case "/api/players":
        return json(await players(db, q));
      default:
        return json({ error: "not found" }, 404);
    }
  } catch (e) {
    if (e instanceof BadRequest) return json({ error: e.message }, 400);
    console.error(e);
    return json({ error: "The trade market could not be read." }, 500);
  }
}
