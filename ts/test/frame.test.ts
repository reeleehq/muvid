import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { cueFrame, sceneFrame, type Cue, type Scene } from "../src";

const golden: Scene = JSON.parse(
  readFileSync(new URL("../../muvid/contract/fixtures/scene/karaoke-two-lines.json", import.meta.url), "utf8"),
);
const BASE = "translate(-50%,-50%)";
const cue = (o: Partial<Cue>): Cue => ({
  text: "word", x: 0.5, y: 0.5, size: 0.1, t_in: 1, t_full: 1.2, colour: "#ffffff", motion: "fade", ...o,
});

describe("golden karaoke scene", () => {
  const word = golden.cues.find((c) => c.text === "paper" && c.extra?.karaoke_part)!;
  it("wipes its own window", () => {
    expect(cueFrame(word, 1.2).clipPath).toBe("inset(0 50.000% 0 0)");
    expect(cueFrame(word, 1.0).clipPath).toBe("inset(0 100.000% 0 0)");
    expect(cueFrame(word, 1.4).clipPath).toBe("inset(0 0.000% 0 0)");
  });
  it("is invisible before t_in and after t_gone", () => {
    expect(cueFrame(word, 0.9).opacity).toBe(0);
    expect(cueFrame(word, 1.0).opacity).toBe(1);
    expect(cueFrame(word, 3.75).opacity).toBe(0);
    expect(cueFrame(word, 100).opacity).toBe(0);
  });
  it("uses the cue's own colour, and the line cue the unsung one", () => {
    expect(cueFrame(word, 1.2).colour).toBe("#e0533d");
    expect(cueFrame(golden.cues[0]!, 1.2).colour).toBe("#4a4a52");
    expect(cueFrame(golden.cues[0]!, 1.2).clipPath).toBe("none");
  });
  it("fades the line cue in over t_in..t_full and out over t_out..t_gone", () => {
    const line = golden.cues[0]!;
    expect(cueFrame(line, 0).opacity).toBe(0);
    expect(cueFrame(line, 0.2).opacity).toBe(1);
    expect(cueFrame(line, 3.5).opacity).toBe(1);
    expect(cueFrame(line, 3.75).opacity).toBe(0);
  });
  it("sceneFrame is cueFrame per cue", () => {
    expect(sceneFrame(golden, 1.7)).toEqual(golden.cues.map((c) => cueFrame(c, 1.7)));
  });
});

describe("motions", () => {
  it("pop overshoots then settles", () => {
    expect(cueFrame(cue({ motion: "pop" }), 1).transform).toBe(`${BASE} scale(1.1200)`);
    expect(cueFrame(cue({ motion: "pop" }), 1.13).transform).toBe(`${BASE} scale(1.0150)`);
    expect(cueFrame(cue({ motion: "pop" }), 1.26).transform).toBe(`${BASE} scale(1.0000)`);
  });
  it("rise starts below and arrives", () => {
    const c = cue({ motion: "rise", t_full: 2 });
    expect(cueFrame(c, 1).transform).toBe(`${BASE} translateY(0.3500em)`);
    expect(cueFrame(c, 1.2).transform).toBe(`${BASE} translateY(0.1792em)`);
    expect(cueFrame(c, 2).transform).toBe(`${BASE} translateY(0.0000em)`);
  });
  it("fade has a plain transform and null typed", () => {
    const f = cueFrame(cue({}), 1.1);
    expect(f.transform).toBe(BASE);
    expect(f.typed).toBeNull();
  });
  it("dim_from recedes towards dim_colour", () => {
    const c = cue({ dim_colour: "#000000", dim_from: 2 });
    expect(cueFrame(c, 1.5).colour).toBe("rgb(255,255,255)"); // mixing at f=0, as the server drawer does
    expect(cueFrame(c, 2.15).colour).toBe("rgb(32,32,32)");
    expect(cueFrame(c, 3).colour).toBe("rgb(0,0,0)");
  });
  it("ignite_at lights a dim cue when sung", () => {
    const c = cue({ dim_colour: "#000000", extra: { ignite_at: 2 } as Cue["extra"] });
    expect(cueFrame(c, 1.5).colour).toBe("rgb(0,0,0)");
    expect(cueFrame(c, 2.15).colour).toBe("rgb(223,223,223)");
    expect(cueFrame(c, 3).colour).toBe("rgb(255,255,255)");
  });
  it("typewriter counts characters", () => {
    const c = cue({ motion: "typewriter", text: "abcd", t_full: 1 });
    expect(cueFrame(c, 0.9).typed).toBe(0);
    expect(cueFrame(c, 1).typed).toBe(1);
    expect(cueFrame(c, 1.05).typed).toBe(2);
    expect(cueFrame(c, 1.2).typed).toBe(4);
    // compressed to fit a short window
    const short = cue({ motion: "typewriter", text: "abcd", t_full: 1, extra: { wipe_end: 1.1 } });
    expect(cueFrame(short, 1.05).typed).toBe(3);
  });
  it("accepts constants", () => {
    const k = { popS: 1, popAmount: 0.5, riseEm: 1, dimS: 1, typeCharS: 1, lineHeight: 1, fontFallback: "" };
    expect(cueFrame(cue({ motion: "pop" }), 1, k).transform).toBe(`${BASE} scale(1.5000)`);
  });
});
