import { readdirSync, readFileSync, statSync } from "node:fs";
import { describe, expect, it } from "vitest";

const FORBIDDEN = [
  "Date.now", "requestAnimationFrame", "setTimeout", "setInterval", "Math.random",
  "performance.now", "transition", "animation", "@keyframes",
];

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = dir + n;
    return statSync(p).isDirectory() ? sources(p + "/") : /\.(ts|json)$/.test(n) ? [p] : [];
  });
}

describe("the drawer owns no clock", () => {
  const SRC = new URL("../src/", import.meta.url).pathname;
  for (const f of sources(SRC)) {
    it(`${f.slice(SRC.length)} has no wall-clock or animation token`, () => {
      // a comment may say what is absent only if it avoids the token: strip nothing
      const text = readFileSync(f, "utf8");
      expect(FORBIDDEN.filter((t) => text.includes(t))).toEqual([]);
    });
  }
});
