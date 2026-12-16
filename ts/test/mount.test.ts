// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { mountScene, type Scene } from "../src";

const golden: Scene = JSON.parse(
  readFileSync(resolve(process.cwd(), "../muvid/contract/fixtures/scene/karaoke-two-lines.json"), "utf8"),
);
const TIMES = [0, 0.3, 1.0, 1.2, 1.45, 2.2, 3.6, 3.8, 7];

describe("mountScene", () => {
  it("makes one .cue per cue and counts them", () => {
    const root = document.createElement("div");
    const d = mountScene(root, golden);
    expect(root.querySelectorAll(".cue").length).toBe(golden.cues.length);
    expect(d.cueCount).toBe(golden.cues.length);
  });

  it("is a pure function of t: any call order gives the same DOM", () => {
    const a = document.createElement("div");
    const b = document.createElement("div");
    const da = mountScene(a, golden);
    const db = mountScene(b, golden);
    for (const t of TIMES) da.setTime(t);
    for (const t of [...TIMES].reverse()) db.setTime(t);
    da.setTime(1.2);
    db.setTime(1.2);
    expect(a.innerHTML).toBe(b.innerHTML);
    db.setTime(3.9);
    da.setTime(0.1);
    da.setTime(3.9);
    expect(a.innerHTML).toBe(b.innerHTML);
  });

  it("typewriter cues get a span per character, revealed by visibility", () => {
    const root = document.createElement("div");
    const scene: Scene = {
      ...golden,
      cues: [{ text: "abc", x: 0.5, y: 0.5, size: 0.1, t_in: 1, t_full: 1, colour: "#ffffff", motion: "typewriter" }],
    };
    const d = mountScene(root, scene);
    const spans = [...root.querySelectorAll("span")] as HTMLElement[];
    expect(spans.map((s) => s.textContent)).toEqual(["a", "b", "c"]);
    d.setTime(1.05);
    expect(spans.map((s) => s.style.visibility)).toEqual(["visible", "visible", "hidden"]);
  });

  it("places a cue by its centre (cqh sizes are checked in a real browser by the Python suite)", () => {
    const root = document.createElement("div");
    mountScene(root, golden);
    const el = root.querySelector(".cue") as HTMLElement;
    expect(el.style.left).toBe("50.0000%");
    expect(el.style.top).toBe("80.0000%");
    expect(el.style.transform).toBe("translate(-50%,-50%)");
  });

  it("refuses a colour that is not #rrggbb", () => {
    const root = document.createElement("div");
    expect(() => mountScene(root, { ...golden, background: "red" })).toThrow(/#rrggbb/);
    const bad = { ...golden, cues: [{ ...golden.cues[0]!, colour: "#fff" }] };
    expect(() => mountScene(root, bad)).toThrow(/cue.colour/);
  });

  it("destroy removes the stage", () => {
    const root = document.createElement("div");
    const d = mountScene(root, golden);
    expect(root.childElementCount).toBe(1);
    d.destroy();
    expect(root.childElementCount).toBe(0);
  });
});
