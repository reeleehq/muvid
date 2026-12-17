import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { LookSchema, SceneSchema } from "../src";

const ROOT = new URL("../../muvid/contract/fixtures/", import.meta.url).pathname;
const SCHEMAS = { scene: SceneSchema, look: LookSchema } as const;
const load = (p: string) => JSON.parse(readFileSync(p, "utf8"));
const jsons = (d: string) => readdirSync(d).filter((f) => f.endsWith(".json")).map((f) => d + f);

for (const [name, schema] of Object.entries(SCHEMAS)) {
  const dir = `${ROOT}${name}/`;
  describe(`${name} contract fixtures`, () => {
    for (const f of jsons(dir)) {
      it(`parses ${f.split("/").pop()}`, () => {
        expect(schema.safeParse(load(f)).success).toBe(true);
      });
    }
    for (const f of jsons(dir + "invalid/")) {
      it(`rejects invalid/${f.split("/").pop()}`, () => {
        expect(schema.safeParse(load(f)).success).toBe(false);
      });
    }
  });
}
