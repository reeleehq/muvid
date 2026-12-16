import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { SceneSchema } from "../src";

const DIR = new URL("../../muvid/contract/fixtures/scene/", import.meta.url).pathname;
const load = (p: string) => JSON.parse(readFileSync(p, "utf8"));
const jsons = (d: string) => readdirSync(d).filter((f) => f.endsWith(".json")).map((f) => d + f);

describe("contract fixtures", () => {
  for (const f of jsons(DIR)) {
    it(`parses ${f.split("/").pop()}`, () => {
      expect(SceneSchema.safeParse(load(f)).success).toBe(true);
    });
  }
  for (const f of jsons(DIR + "invalid/")) {
    it(`rejects invalid/${f.split("/").pop()}`, () => {
      expect(SceneSchema.safeParse(load(f)).success).toBe(false);
    });
  }
});
