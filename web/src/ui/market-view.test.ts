import { JSDOM, VirtualConsole } from "jsdom";
import { describe, expect, it } from "vitest";
import { fixtureText } from "../testing/fixture";
import { BOARD_SOURCES, mountBoard } from "./board";

type Player = { id: string; name: string; pos: string; team: string };
type Data = { league_id: string; teams: { rid: number; name: string; players: Player[] }[] };

const HOSTILE = `<img src=x onerror="window.__xss=1">`;
const result = (over: Record<string, unknown> = {}) => ({
  pid: "1001", name: "Player Bix", pos: "RB", dpNow: 5000, fetch: 5500, gapPct: 10, n: 6, few: false, skipped: 0, partial: false, leagues: 140,
  rows: [{ date: "2026-11-02", where: "12T SF 0.5PPR", got: ["Player Bix"], gave: ["2027 R1", "Player Cod"], ratio: 1.1, weight: 0.9 }],
  ...over,
});

/** The board in a window of its own, with a fake market bridge when `bridge` is true. */
function mount(bridge: boolean, answer = result()) {
  const data = JSON.parse(fixtureText("expected/board-data.json")) as Data;
  const errors: unknown[] = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (e) => errors.push(e));
  const dom = new JSDOM('<!doctype html><html><head></head><body><main id="site-main"></main></body></html>', {
    url: "http://localhost/board?league=42&team=Team+3",
    runScripts: "dangerously",
    pretendToBeVisual: true,
    virtualConsole,
  });
  const { window } = dom;
  const calls: { player: unknown[][]; scan: unknown[][] } = { player: [], scan: [] };
  let listener: ((p: unknown) => void) | null = null;
  let answerNow: Record<string, unknown> = answer;
  if (bridge) {
    (window as unknown as { __MARKET__: unknown }).__MARKET__ = {
      player: async (...args: unknown[]) => (calls.player.push(args), answerNow),
      scan: async (...args: unknown[]) => (calls.scan.push(args), { found: 150, target: 150, seasonsDone: 290, seasonsTotal: 290, phase: "trades" }),
      onProgress: (cb: (p: unknown) => void) => void (listener = cb),
      progress: () => ({ found: 62, target: 150, seasonsDone: 0, seasonsTotal: 0, phase: "discover", done: false }),
    };
  }
  mountBoard(window.document, BOARD_SOURCES, data as unknown as Record<string, unknown>);
  const doc = window.document;
  const tick = () => new Promise((r) => setTimeout(r, 0));
  const view = () => doc.getElementById("market")!;
  const first = data.teams[0]!.players[0]!;
  const search = async (p: Player = first) => {
    const input = doc.querySelector<HTMLInputElement>("#m-q")!;
    const option = [...doc.querySelectorAll<HTMLOptionElement>("#m-players option")].find((o) => o.dataset.pid === String(p.id))!;
    input.value = option.value;
    input.dispatchEvent(new window.Event("change"));
    await tick();
  };
  const open = () => doc.querySelector<HTMLButtonElement>('#views .view[data-view="market"]')!.click();
  return { window, doc, data, errors, calls, view, search, open, tick, first, emit: (p: unknown) => listener?.(p), set: (a: Record<string, unknown>) => (answerNow = a) };
}

describe("the Player market view", () => {
  it("shows Player market only with a bridge", () => {
    expect(mount(false).doc.querySelector('#views .view[data-view="market"]')).toBeNull();
    const m = mount(true);
    expect(m.doc.querySelector('#views .view[data-view="market"]')!.textContent).toBe("Player market");
    expect(m.errors).toEqual([]);
  });

  it("search lists every rostered player", () => {
    const m = mount(true);
    m.open();
    const ids = [...m.doc.querySelectorAll<HTMLOptionElement>("#m-players option")].map((o) => o.dataset.pid);
    const rostered = m.data.teams.flatMap((t) => t.players.map((p) => String(p.id)));
    expect(new Set(ids)).toEqual(new Set(rostered));
    expect(m.view().textContent).toContain("scanning leagues: 62 of ~150");
  });

  it("renders the headline and rows for a result", async () => {
    const m = mount(true);
    m.open();
    await m.search();
    expect(m.calls.player).toEqual([[String(m.first.id), "format", 2]]);
    const text = m.view().textContent!;
    expect(text).toContain("Fetches about 5,500 this week");
    expect(text).toContain("DynastyProcess 5,000");
    expect(text).toContain("+10%");
    expect(text).toContain("from 6 trades · your format · last 2 years · most weight on the last 4 months");
    const cells = [...m.view().querySelectorAll("table.ht tbody tr td")].map((td) => td.textContent);
    expect(cells).toEqual(["2026-11-02", "12T SF 0.5PPR", "Player Bix", "2027 R1, Player Cod", "1.10×"]);
    const heads = [...m.view().querySelectorAll("table.ht thead th")].map((th) => th.textContent);
    expect([...m.view().querySelectorAll("table.ht tbody tr td")].slice(1).map((td) => (td as HTMLElement).dataset.l)).toEqual(heads.slice(1));
    expect(m.errors).toEqual([]);
  });

  it("few trades puts the scan buttons under the headline", async () => {
    const m = mount(true, result({ n: 3, few: true, fetch: 4800, gapPct: -4 }));
    m.open();
    await m.search();
    const head = m.view().querySelector(".mkt-head")!;
    expect(head.textContent).toContain("Only 3 trades: a rough read");
    expect(m.view().textContent).toContain("−4%");
    expect([...head.querySelectorAll("button")].map((b) => b.textContent)).toEqual(["Scan older trades", "Scan all leagues"]);
  });

  it("no trades says so and offers both scans", async () => {
    const m = mount(true, result({ n: 0, few: true, fetch: null, gapPct: null, rows: [] }));
    m.open();
    await m.search();
    expect(m.view().textContent).toContain(`No trades found for Player Bix`);
    expect(m.view().querySelectorAll(".mkt-head button")).toHaveLength(2);
    expect(m.view().querySelector("table.ht")).toBeNull();
  });

  it("scan all leagues scans then asks again with scope all", async () => {
    const m = mount(true, result({ n: 3, few: true }));
    m.open();
    await m.search();
    [...m.view().querySelectorAll("button")].find((b) => b.textContent === "Scan all leagues")!.click();
    await m.tick();
    await m.tick();
    expect(m.calls.scan).toEqual([["all", 2]]);
    expect(m.calls.player.at(-1)).toEqual([String(m.first.id), "all", 2]);
    expect(m.view().textContent).toContain("all leagues");
    [...m.view().querySelectorAll("button")].find((b) => b.textContent === "Scan older trades")!.click();
    await m.tick();
    await m.tick();
    expect(m.calls.scan.at(-1)).toEqual(["all", 5]);
    expect(m.calls.player.at(-1)).toEqual([String(m.first.id), "all", 5]);
  });

  it("says when the market is still being built", async () => {
    const m = mount(true, result({ partial: true }));
    m.open();
    await m.search();
    expect(m.view().textContent).toContain("still scanning, more to come");
    m.emit({ found: 150, target: 150, seasonsDone: 290, seasonsTotal: 290, phase: "trades", done: true });
    expect(m.view().textContent).toContain("market ready: 150 leagues");
  });

  it("escapes names in market rows", async () => {
    const m = mount(true, result({ rows: [{ date: "2026-11-02", where: HOSTILE, got: [HOSTILE], gave: ["x"], ratio: 1, weight: 1 }] }));
    m.open();
    await m.search();
    expect(m.view().textContent).toContain(HOSTILE);
    expect(m.doc.querySelectorAll("img")).toHaveLength(0);
  });
});
