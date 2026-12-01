import { JSDOM, VirtualConsole } from "jsdom";
import { describe, expect, it } from "vitest";
import { fixtureText } from "../testing/fixture";
import { BOARD_SOURCES, mountBoard } from "./board";

type Player = { id: string; name: string; pos: string; team: string };
type Data = { me_rid: number; teams: { rid: number; name: string; players: Player[] }[] };

const HOSTILE = `<img src=x onerror="window.__xss=1">`;
const row = (p: { id: string; name: string; pos: string }, ratio: number, n = 8) =>
  ({ pid: String(p.id), name: p.name, pos: p.pos, ratio, n, dpNow: 5000, fetch: Math.round(5000 * ratio) });

/** The board with a fake market API answering `lists` per scope and `player` with `answer`. */
function mount(lists: (scope: string) => unknown, answer: Record<string, unknown> = {}) {
  const data = JSON.parse(fixtureText("expected/board-data.json")) as Data;
  const errors: unknown[] = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (e) => errors.push(e));
  const dom = new JSDOM('<!doctype html><html><head></head><body></body></html>', {
    url: "http://localhost/board?league=42&team=Team+3", runScripts: "dangerously", pretendToBeVisual: true, virtualConsole,
  });
  const { window } = dom;
  const calls: { lists: string[]; player: unknown[][] } = { lists: [], player: [] };
  (window as unknown as { __MARKET__: unknown }).__MARKET__ = {
    trades: async () => ({ trades: [], next: null }),
    players: async () => [],
    lists: async (scope: string) => (calls.lists.push(scope), lists(scope)),
    player: async (...a: unknown[]) => (calls.player.push(a), { pid: "1", name: "Player Bix", pos: "RB", dpNow: 5000, ratio: 1.1, fetch: 5500, n: 6, recent: [], ...answer }),
  };
  mountBoard(window.document, BOARD_SOURCES, data as unknown as Record<string, unknown>);
  const doc = window.document;
  const tick = async () => { for (let k = 0; k < 3; k++) await new Promise((r) => setTimeout(r, 0)); };
  const view = () => doc.getElementById("market")!;
  const me = data.teams.find((t) => t.rid === data.me_rid)!;
  const them = data.teams.find((t) => t.rid !== data.me_rid && t.players.length)!;
  const open = async () => { doc.querySelector<HTMLButtonElement>('#views .view[data-view="market"]')!.click(); await tick(); };
  const search = async (p: Player) => {
    const input = doc.querySelector<HTMLInputElement>("#m-q")!;
    input.value = `${p.name} · ${p.pos}`;
    input.dispatchEvent(new window.Event("change"));
    await tick();
  };
  return { window, doc, data, errors, calls, view, me, them, open, search, tick };
}

describe("the Player market view", () => {
  it("renders both lists with tags", async () => {
    let m!: ReturnType<typeof mount>;
    m = mount(() => ({ asof: "2026-11-20T07:00:00Z", overrated: [row(m.me.players[0]!, 1.3)], underrated: [row(m.them.players[0]!, 0.7)] }));
    await m.open();
    const over = m.view().querySelector("[data-list=over]")!.textContent!;
    const under = m.view().querySelector("[data-list=under]")!.textContent!;
    expect(over).toContain(m.me.players[0]!.name);
    expect(over).toContain("Yours: sell");
    expect(over).toContain("6,500");
    expect(over).toContain("+30%");
    expect(under).toContain(m.them.players[0]!.name);
    expect(under).toContain(m.them.name);
    expect(under).toContain("−30%");
    expect(m.calls.lists).toEqual(["format"]);
    expect(m.errors).toEqual([]);
  });

  it("empty format lists offer all leagues", async () => {
    const m = mount(() => ({ asof: null, overrated: [], underrated: [] }));
    await m.open();
    expect(m.view().textContent).toContain("Not enough trades in leagues like yours yet");
    m.view().querySelector<HTMLButtonElement>("[data-empty-all]")!.click();
    await m.tick();
    expect(m.calls.lists).toEqual(["format", "all"]);
  });

  it("scope switch asks lists for all leagues", async () => {
    const m = mount(() => ({ asof: null, overrated: [], underrated: [] }));
    await m.open();
    m.view().querySelector<HTMLButtonElement>('[data-mscope="all"]')!.click();
    await m.tick();
    expect(m.calls.lists).toEqual(["format", "all"]);
    expect(m.view().querySelector('[data-mscope="all"]')!.getAttribute("aria-pressed")).toBe("true");
  });

  it("single player headline", async () => {
    const m = mount(() => ({ asof: null, overrated: [], underrated: [] }));
    await m.open();
    await m.search(m.me.players[0]!);
    expect(m.calls.player).toEqual([[String(m.me.players[0]!.id), "format"]]);
    const text = m.view().textContent!;
    expect(text).toContain("Fetches about 5,500 this week");
    expect(text).toContain("DynastyProcess 5,000");
    expect(text).toContain("+10%");
    expect(text).toContain("from 6 trades");
  });

  it("one trade reads singular, and no trades says so", async () => {
    const m = mount(() => ({ asof: null, overrated: [], underrated: [] }), { n: 1 });
    await m.open();
    await m.search(m.me.players[0]!);
    expect(m.view().textContent).toContain("Only 1 trade: a rough read");
    const z = mount(() => ({ asof: null, overrated: [], underrated: [] }), { n: 0, ratio: null, fetch: null, name: "Player Bix" });
    await z.open();
    await z.search(z.me.players[0]!);
    expect(z.view().textContent).toContain("No trades found for Player Bix");
  });

  it("escapes names from the market", async () => {
    const m = mount(() => ({ asof: null, overrated: [row({ id: "9", name: HOSTILE, pos: "WR" }, 1.5)], underrated: [] }));
    await m.open();
    expect(m.view().textContent).toContain(HOSTILE);
    expect(m.view().querySelector("img")).toBeNull();
  });

  it("shows the API's failure", async () => {
    const m = mount(() => { throw new Error("The trade market is not available right now."); });
    await m.open();
    expect(m.view().textContent).toContain("The trade market is not available right now.");
  });
});
