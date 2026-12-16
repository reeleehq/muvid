// Builds dist/ (ESM + types, via tsc) and the committed IIFE bundle that muvid's
// Python web renderer inlines into its page. Deterministic: no timestamps.
import { build } from "esbuild";
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";

const ROOT = new URL("../", import.meta.url).pathname;
const IIFE_OUT = new URL("../../muvid/lyricvid/web/lyric_scene.iife.js", import.meta.url).pathname;
const HEADER = "/* generated from ts/ by `npm run build`; do not edit */\n";

await build({
  entryPoints: [ROOT + "src/index.ts"],
  bundle: true,
  format: "esm",
  platform: "neutral",
  target: "es2020",
  outfile: ROOT + "dist/index.js",
  external: ["zod"],
  legalComments: "none",
});
execFileSync("npx", ["tsc", "-p", "tsconfig.build.json"], { cwd: ROOT, stdio: "inherit" });

await build({
  entryPoints: [ROOT + "src/iife.ts"],
  bundle: true,
  format: "iife",
  target: "es2020",
  minify: true,
  legalComments: "none",
  outfile: IIFE_OUT,
});
writeFileSync(IIFE_OUT, HEADER + readFileSync(IIFE_OUT, "utf8"));
console.log("built dist/ and", IIFE_OUT);
