import { JSDOM, VirtualConsole } from "jsdom";
import { describe, expect, it } from "vitest";
import { fixtureText } from "../testing/fixture";
import { BOARD_SOURCES, mountBoard } from "./board";

type Asset = { kind: string; id?: string; label: string };
type Trade = { id: string; date: string; season: number; sides: { gets: Asset[] }[] };
type Data = { teams: { players: { id: string; name: string; pos: string; team: string }[] }[]; trade_history: { trades: Trade[] } };

const HOSTILE = `<img src=x onerror="window.__xss=1">`;
const other = (id: string, date: string, name = "Player Zed") => ({
  id, date, season: 2026, week: 3, label: "10T 1QB PPR",
  sides: [
    { side: "A", faab: 0, gets: [{ kind: "player", pid: "9001", name, pos: "WR", then: 3000, now: 3500 }] },
    { side: "B", faab: 5, gets: [{ kind: "pick", season: 2027, round: 1, then: 2800, now: null }] },
  ],
});

/** The board in a window of its own with a fake market API; `pages` answers trades() calls in order. */
function mount(pages: { trades: unknown[]; next: string | null }[] = [{ trades: [], next: null }]) {
  const data = JSON.parse(fixtureText("expected/board-data.json")) as Data;
  const errors: unknown[] = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (e) => errors.push(e));
  const dom = new JSDOM('<!doctype html><html><head></head><body></body></html>', {
    url: "http://localhost/board?league=42&team=Team+3", runScripts: "dangerously", pretendToBeVisual: true, virtualConsole,
  });
  const { window } = dom;
  const calls: { trades: Record<string, unknown>[]; players: string[] } = { trades: [], players: [] };
  let k = 0;
  (window as unknown as { __MARKET__: unknown }).__MARKET__ = {
    trades: async (q: Record<string, unknown>) => (calls.trades.push(q), pages[Math.min(k++, pages.length - 1)]),
    players: async (q: string) => (calls.players.push(q), [{ pid: "9001", name: "Player Zed", pos: "WR" }]),
    lists: async () => ({ asof: null, overrated: [], underrated: [] }),
    player: async () => ({}),
  };
  mountBoard(window.document, BOARD_SOURCES, data as unknown as Record<string, unknown>);
  const doc = window.document;
  const tick = () => new Promise((r) => setTimeout(r, 0));
  doc.querySelector<HTMLButtonElement>('#views .view[data-view="history"]')!.click();
  const input = () => doc.querySelector<HTMLInputElement>("#h-q")!;
  const add = async (label: string) => {
    input().value = label;
    input().dispatchEvent(new window.Event("change"));
    await tick();
  };
  const cards = () => [...doc.querySelectorAll("#history .tcard")];
  const scope = async (s: string) => {
    doc.querySelector<HTMLButtonElement>(`#history [data-scope="${s}"]`)!.click();
    await tick();
    await tick();
  };
  return { window, doc, data, errors, calls, input, add, cards, scope, tick };
}

/** A rostered player who is in at least one of the league's trades, and those trades. */
function tradedPlayer(data: Data) {
  const ids = new Set(data.trade_history.trades.flatMap((t) => t.sides.flatMap((s) => s.gets.filter((a) => a.kind === "player").map((a) => String(a.id)))));
  const p = data.teams.flatMap((t) => t.players).find((x) => ids.has(String(x.id)))!;
  const trades = data.trade_history.trades.filter((t) => t.sides.some((s) => s.gets.some((a) => String(a.id) === String(p.id))));
  return { p, trades, label: `${p.name} · ${p.pos}` };
}

describe("League trades: player filter", () => {
  it("adds and removes player chips", async () => {
    const m = mount();
    const { p, label } = tradedPlayer(m.data);
    await m.add(label);
    const chip = m.doc.querySelector<HTMLButtonElement>(`#history .pchip[data-pid="${p.id}"]`)!;
    expect(chip.textContent).toContain(p.name);
    expect(m.input().value).toBe("");
    chip.click();
    expect(m.doc.querySelector("#history .pchip")).toBeNull();
    expect(m.errors).toEqual([]);
  });

  it("league scope filters by any chip", async () => {
    const m = mount();
    const all = m.cards().length;
    const { trades, label } = tradedPlayer(m.data);
    await m.add(label);
    expect(m.cards()).toHaveLength(trades.length);
    expect(trades.length).toBeLessThan(all);
    expect(m.calls.trades).toEqual([]);
  });

  it("searches the market's players after two letters", async () => {
    const m = mount();
    m.input().value = "ze";
    m.input().dispatchEvent(new m.window.Event("input"));
    await m.tick();
    expect(m.calls.players).toEqual(["ze"]);
    await m.add("Player Zed · WR");
    expect(m.doc.querySelector('#history .pchip[data-pid="9001"]')).not.toBeNull();
  });
});

describe("League trades: wider scopes", () => {
  it("same-format scope asks the API with chips and season", async () => {
    const m = mount();
    const { p, label } = tradedPlayer(m.data);
    await m.add(label);
    await m.scope("format");
    expect(m.calls.trades).toEqual([{ scope: "format", players: [String(p.id)], season: null, before: null }]);
    await m.scope("all");
    expect(m.calls.trades[1]).toMatchObject({ scope: "all" });
  });

  it("drops API trades already in the league", async () => {
    const m0 = mount();
    const own = m0.data.trade_history.trades[0]!;
    const m = mount([{ trades: [other(own.id, own.date), other("X1", "2026-11-01")], next: null }]);
    await m.scope("format");
    expect(m.doc.querySelectorAll("#history .tcard.other")).toHaveLength(1);
    expect(m.cards()).toHaveLength(m.data.trade_history.trades.length + 1);
  });

  it("load more appends the next page", async () => {
    const m = mount([{ trades: [other("X1", "2026-11-02")], next: "17:X1" }, { trades: [other("X2", "2026-11-01")], next: null }]);
    await m.scope("all");
    m.doc.querySelector<HTMLButtonElement>("#history [data-more]")!.click();
    await m.tick();
    await m.tick();
    expect(m.calls.trades[1]).toMatchObject({ scope: "all", before: "17:X1" });
    expect(m.doc.querySelectorAll("#history .tcard.other")).toHaveLength(2);
    expect(m.doc.querySelector("#history [data-more]")).toBeNull();
  });

  it("other league cards show only the format label", async () => {
    const m = mount([{ trades: [other("X1", "2026-11-02", HOSTILE)], next: null }]);
    await m.scope("format");
    const card = m.doc.querySelector("#history .tcard.other")!;
    expect(card.textContent).toContain("10T 1QB PPR");
    expect(card.textContent).toContain("Side A");
    expect(card.textContent).toContain("2027 R1");
    expect(card.textContent).toContain(HOSTILE);
    expect(card.querySelector("img")).toBeNull();
    expect((m.window as unknown as { __xss?: number }).__xss).toBeUndefined();
  });

  it("shows the API's failure instead of the list", async () => {
    const m = mount();
    (m.window as unknown as { __MARKET__: { trades: () => Promise<never> } }).__MARKET__.trades = async () => { throw new Error("The trade market is not available right now."); };
    await m.scope("format");
    expect(m.doc.getElementById("history")!.textContent).toContain("The trade market is not available right now.");
  });
});
