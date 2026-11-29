// The board page: runs the report in the engine worker with a progress list, then shows the CLI's trade board.
import css from "../../../rebuild/templates/board.css?raw";
import body from "../../../rebuild/templates/board_body.html?raw";
import boardJs from "../../../rebuild/templates/board.js?raw";
import weightsJs from "../../../rebuild/templates/board_weights.js?raw";
import { createEngine, type EngineClient, type WorkerLike } from "../engine/client";
import type { MarketScope } from "../engine/python";
import { YEARS_DEFAULT, type MarketProgress, type MarketResult } from "../report/market";
import type { RunResult } from "../report/run";
import { validLeagueId } from "./form";

export type BoardSources = { css: string; body: string; weightsJs: string; boardJs: string };

/** The trade board's own sources, shared with the CLI (see `render` in rebuild/board.py). */
export const BOARD_SOURCES: BoardSources = { css, body, weightsJs, boardJs };

/** The league and team the page is for, or null when either is missing or blank. */
export function parseQuery(search: string): { leagueId: string; team: string } | null {
  const q = new URLSearchParams(search);
  const leagueId = (q.get("league") ?? "").trim();
  const team = (q.get("team") ?? "").trim();
  return leagueId && team ? { leagueId, team } : null;
}

/** Replaces the page with the board, in the order the CLI's file has it: style, markup, data, weights script, board
 * script. The scripts run as classic scripts; the board script declares top-level consts, so mount once per page. */
export function mountBoard(doc: Document, sources: BoardSources, boardData: Record<string, unknown>): void {
  doc.title = `${String(boardData.league)} Trade Board`;
  const style = doc.createElement("style");
  style.textContent = sources.css;
  doc.head.append(style);
  doc.body.removeAttribute("class");
  doc.body.innerHTML = sources.body;
  (doc.defaultView as unknown as { __BOARD_DATA__: unknown }).__BOARD_DATA__ = boardData;
  for (const text of [sources.weightsJs, sources.boardJs]) {
    const script = doc.createElement("script");
    script.textContent = text;
    doc.body.append(script);
  }
}

function el<K extends keyof HTMLElementTagNameMap>(doc: Document, tag: K, attrs: Record<string, string> = {}, text?: string) {
  const node = doc.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

/** The site's own controls, fixed in a corner and outside the board's markup. */
function controls(doc: Document, win: Window): HTMLElement {
  const box = el(doc, "nav", { class: "site-controls", "aria-label": "Report" });
  box.append(el(doc, "a", { class: "site-btn", href: "/" }, "New report"));
  const refresh = el(doc, "button", { class: "site-btn", type: "button", title: "Fetch the league again and rebuild" }, "Refresh data");
  refresh.addEventListener("click", () => {
    const url = new URL(win.location.href);
    url.searchParams.set("fresh", "1");
    win.location.replace(url.href);
  });
  box.append(refresh);
  return box;
}

/** Room under the board for the fixed controls, so they never cover its last lines. */
export const CONTROLS_CLEARANCE = "calc(72px + env(safe-area-inset-bottom, 0px))";

/** Shown above the board when no shipped benchmark matches the league's format (the summary's benchmark is null). */
export const NO_BENCHMARK_NOTICE =
  "No comparison pool exists for this league's format yet, so roster depth is graded as average. Calls and deals may differ from a full run.";

/** What the page says above the board: what the report itself lacks, then what this run could not load. */
export function boardNotices(report: RunResult): string[] {
  return [...(report.summary.benchmark === null ? [NO_BENCHMARK_NOTICE] : []), ...report.notices];
}

/** The notices as text, in the site's own markup and outside the board's. */
function noticeList(doc: Document, notices: string[]): HTMLElement {
  const box = el(doc, "div", { class: "site-notices" });
  for (const text of notices) box.append(el(doc, "p", { class: "site-notice", role: "note" }, text));
  return box;
}

/** What board.js reads as window.__MARKET__: the page's way to the player market in the engine worker. */
export type MarketBridge = {
  player(playerId: string, scope: MarketScope, years: number): Promise<MarketResult>;
  scan(scope: MarketScope, years: number): Promise<MarketProgress>;
  onProgress(cb: (p: MarketState) => void): void;
  progress(): MarketState | null;
};
/** A scan's progress, and whether that scan has finished (or failed: phase "failed"). */
export type MarketState = MarketProgress & { done: boolean };

const FAILED: MarketProgress = { found: 0, target: 0, seasonsDone: 0, seasonsTotal: 0, phase: "failed" };

/** The bridge for one league. Scans run one at a time, in the order asked; each holds Sleeper to the scan's own rate,
 * so two at once would double it. A scan of all leagues runs the format scan at the same window first (it is quick
 * when that one is already stored). */
export function marketBridge(engine: EngineClient, leagueId: string): MarketBridge {
  let state: MarketState | null = null;
  const listeners: Array<(p: MarketState) => void> = [];
  const emit = (p: MarketState) => {
    state = p;
    for (const cb of listeners) cb(p);
  };
  let queue: Promise<unknown> = Promise.resolve();
  return {
    player: (playerId, scope, years) => engine.marketPlayer({ leagueId, playerId, scope, years }),
    scan(scope, years) {
      // An all-leagues result also reads the format leagues, so their seasons must exist at the same window first.
      const one = (sc: MarketScope) => engine.marketScan({ leagueId, scope: sc, years }, (p) => emit({ ...p, done: false }));
      const run = queue.then(() =>
        (scope === "all" ? one("format").then(() => one("all")) : one(scope)).then(
          (p) => (emit({ ...p, done: true }), p),
          (e: unknown) => {
            emit({ ...(state ?? FAILED), phase: "failed", done: true });
            throw e;
          },
        ),
      );
      queue = run.catch(() => {});
      return run;
    },
    onProgress: (cb) => void listeners.push(cb),
    progress: () => state,
  };
}

export type BoardWorker = WorkerLike & { terminate(): void };
const engineWorker = (): BoardWorker =>
  new Worker(new URL("../engine/worker.ts", import.meta.url), { type: "module" });

/** Runs the board page in `doc`: a progress list, then the board or the error. `createWorker` and `sources` are for
 * tests. */
export function startBoard(
  doc: Document,
  win: Window,
  createWorker: () => BoardWorker = engineWorker,
  sources: BoardSources = BOARD_SOURCES,
): void {
  const main = doc.getElementById("site-main");
  if (!main) throw new Error("the board page is missing #site-main");
  const query = parseQuery(win.location.search);
  if (!query || !validLeagueId(query.leagueId)) {
    const actions = el(doc, "p", { class: "site-actions" });
    actions.append(el(doc, "a", { class: "site-btn site-primary", href: "/" }, "Open the form"));
    main.replaceChildren(
      el(doc, "h1", { class: "site-title" }, "Which league?"),
      el(doc, "p", { class: "site-lede" }, "This page needs a league id and a team."),
      actions,
    );
    return;
  }

  // ?fresh=1 asks for a rebuild once; drop it so a later reload uses the cached report.
  const url = new URL(win.location.href);
  const fresh = url.searchParams.get("fresh") === "1";
  if (fresh) {
    url.searchParams.delete("fresh");
    win.history.replaceState(win.history.state, "", url.href);
  }

  doc.title = `Building the board · The Rebuild`;
  const steps = el(doc, "ol", { class: "site-progress", "aria-live": "polite" });
  const step = (line: string) => {
    steps.lastElementChild?.classList.add("site-done");
    steps.append(el(doc, "li", {}, line));
  };
  main.replaceChildren(
    el(doc, "h1", { class: "site-title" }, "Building the trade board"),
    el(doc, "p", { class: "site-lede" }, `League ${query.leagueId}, team "${query.team}".`),
    steps,
    el(doc, "p", { class: "site-note" }, "The first run downloads the Python engine (about 13 MB). Later runs reuse it, and a report stays cached for 30 minutes."),
  );
  step("starting");

  // "Try again" repeats this run as it was asked for, fresh or not.
  const again = new URL(url.href);
  if (fresh) again.searchParams.set("fresh", "1");

  const worker = createWorker();
  const engine = createEngine(worker);
  engine
    .report({ ...query, ...(fresh ? { fresh: true } : {}) }, step)
    .then((report) => {
      // The worker stays: the player market's scan and lookups run in it.
      const bridge = marketBridge(engine, query.leagueId);
      (win as unknown as { __MARKET__: MarketBridge }).__MARKET__ = bridge;
      mountBoard(doc, sources, report.board_data);
      const notices = boardNotices(report);
      if (notices.length) doc.body.prepend(noticeList(doc, notices));
      doc.body.append(controls(doc, win));
      doc.body.style.paddingBottom = CONTROLS_CLEARANCE;
      bridge.scan("format", YEARS_DEFAULT).catch(() => {}); // a failure shows in the Player market view
    })
    .catch((e: unknown) => {
      worker.terminate();
      doc.title = `No board · The Rebuild`;
      const message = el(doc, "p", { class: "site-message", role: "alert" }, e instanceof Error ? e.message : String(e));
      const actions = el(doc, "p", { class: "site-actions" });
      actions.append(
        el(doc, "a", { class: "site-btn site-primary", href: again.pathname + again.search }, "Try again"),
        el(doc, "a", { class: "site-btn", href: "/" }, "Back to the form"),
      );
      main.replaceChildren(el(doc, "h1", { class: "site-title" }, "No board this time"), message, actions);
      // mountBoard threw after replacing the page (an error inside board.js itself is reported by the browser, not
      // here): put the site's page back so the error screen is styled.
      if (!main.isConnected) {
        doc.body.className = "site-page";
        doc.body.replaceChildren(main);
      }
    });
}
