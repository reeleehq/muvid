import { describe, expect, it } from "vitest";

describe("extra stays open (a renderer hint the schema does not name is kept)", () => {
  it("keeps undeclared and declared extra keys through a parse", async () => {
    const { SceneSchema } = await import("../src/index");
    const golden = JSON.parse(
      (await import("node:fs")).readFileSync(
        new URL("../../muvid/contract/fixtures/scene/karaoke-two-lines.json", import.meta.url),
        "utf8",
      ),
    );
    const cue = { ...golden.cues[0], extra: { ignite_at: 1.5, gloss: 2, page: 0 } };
    const parsed = SceneSchema.parse({ ...golden, cues: [cue] });
    expect(parsed.cues[0]?.extra).toEqual({ ignite_at: 1.5, gloss: 2, page: 0 });
  });
});
