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

describe("the Look's background union", () => {
  it("narrows by kind, typed (tsc checks the field access)", async () => {
    const { readFileSync } = await import("node:fs");
    const { LookSchema } = await import("../src");
    const look = LookSchema.parse(
      JSON.parse(
        readFileSync(new URL("../../muvid/contract/fixtures/look/source-by-lyrics.json", import.meta.url), "utf8"),
      ),
    );
    const bg = look.background;
    if (bg?.kind !== "source") throw new Error("expected a source background");
    expect(bg.providers.map((p) => p.name)).toEqual(["wikimedia", "internet_archive", "folder"]);
    expect(bg.media).toEqual(["video", "image"]);
    expect(bg.seed).toBe(3);
  });
});
