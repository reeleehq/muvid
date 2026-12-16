/**
 * The DOM drawer: mount a Scene once, then drive it with the audio clock.
 *
 * Does in the DOM what the server's page did (muvid#459): one absolutely
 * positioned element per cue, placed once and never moved, so words never
 * reflow. Only opacity, transform, colour, clip-path and per-character
 * visibility change, and every one of them is `cueFrame(cue, t)`. The caches
 * below only skip redundant writes; they never decide a value, so `setTime` is a
 * pure function of `t` whatever order it is called in. The drawer owns no clock:
 * the caller passes the time.
 */
import { DEFAULT_CONSTANTS, type DrawerConstants } from "./constants";
import { cueFrame } from "./frame";
import type { Cue, Scene } from "./generated/scene";

export interface SceneDrawer {
  /** A pure function of `t`: any order of calls gives the same frame. */
  setTime(t: number): void;
  readonly cueCount: number;
  /** Removes what `mountScene` added. */
  destroy(): void;
}

export interface MountOptions {
  constants?: Partial<DrawerConstants>;
}

const HEX = /^#[0-9a-fA-F]{6}$/;

function checkColour(value: unknown, what: string): string {
  if (typeof value !== "string" || !HEX.test(value)) {
    throw new Error(`${what} must be a #rrggbb colour, got ${JSON.stringify(value)}`);
  }
  return value;
}

/** The treatment's family, quoted and de-fanged, ahead of the fallbacks. */
export function fontStack(family: string | undefined, fallback: string): string {
  const clean = (family ?? "").replace(/"/g, "").replace(/\\/g, "").replace(/;/g, "").trim();
  return clean ? `"${clean}", ${fallback}` : fallback;
}

interface Item {
  cue: Cue;
  el: HTMLElement;
  chars: HTMLElement[] | null;
  opacity: string;
  transform: string;
  colour: string;
  clip: string;
  typed: number;
}

function buildCue(doc: Document, cue: Cue, scene: Scene, k: DrawerConstants): Item {
  checkColour(cue.colour ?? "#ffffff", "cue.colour");
  if (cue.dim_colour != null) checkColour(cue.dim_colour, "cue.dim_colour");

  const typo = scene.typography;
  const el = doc.createElement("div");
  el.className = "cue";
  const s = el.style;
  s.position = "absolute";
  s.left = `${(cue.x * 100).toFixed(4)}%`;
  s.top = `${(cue.y * 100).toFixed(4)}%`;
  s.setProperty("font-size", `${(cue.size * 100).toFixed(4)}cqh`);
  s.zIndex = String(Math.trunc(cue.layer ?? 0));
  s.whiteSpace = "pre";
  s.lineHeight = String(k.lineHeight);
  s.fontFamily = fontStack(typo.family ?? "DejaVu Sans", k.fontFallback);
  s.fontWeight = String(Math.trunc(typo.weight ?? 700));
  if (typo.tracking) {
    // letter-spacing is added after EVERY glyph including the last, so the box is
    // one tracking wider on the right than its ink; the matching left padding puts
    // the ink back in the middle, which translate(-50%) then centres on x.
    s.letterSpacing = `${typo.tracking}em`;
    s.paddingLeft = `${typo.tracking}em`;
  }
  s.transform = "translate(-50%,-50%)";
  s.opacity = "0";
  s.setProperty("will-change", "opacity, transform");

  let chars: HTMLElement[] | null = null;
  if (cue.motion === "typewriter") {
    // every glyph is present from the start and revealed with `visibility`, never
    // by changing the text: typing must not move the characters already there
    chars = [...cue.text].map((ch) => {
      const span = doc.createElement("span");
      span.textContent = ch;
      span.style.visibility = "hidden";
      el.appendChild(span);
      return span;
    });
  } else {
    el.textContent = cue.text;
  }
  return { cue, el, chars, opacity: "", transform: "", colour: "", clip: "", typed: -1 };
}

export function mountScene(
  container: HTMLElement,
  scene: Scene,
  opts: MountOptions = {},
): SceneDrawer {
  const k: DrawerConstants = { ...DEFAULT_CONSTANTS, ...opts.constants };
  const doc = container.ownerDocument;
  const bg = checkColour(scene.background, "scene.background");

  const stage = doc.createElement("div");
  stage.className = "muvid-stage";
  const ss = stage.style;
  ss.position = "absolute";
  ss.setProperty("inset", "0");
  ss.setProperty("container-type", "size");
  ss.background = bg;
  ss.overflow = "hidden";

  const items = scene.cues.map((c) => buildCue(doc, c, scene, k));
  for (const it of items) stage.appendChild(it.el);
  container.appendChild(stage);

  function setTime(t: number): void {
    for (const it of items) {
      const f = cueFrame(it.cue, t, k);
      const op = f.opacity.toFixed(4);
      if (op !== it.opacity) {
        it.el.style.opacity = op;
        it.opacity = op;
      }
      if (f.transform !== it.transform) {
        it.el.style.transform = f.transform;
        it.transform = f.transform;
      }
      if (f.colour !== it.colour) {
        it.el.style.color = f.colour;
        it.colour = f.colour;
      }
      if (f.clipPath !== it.clip) {
        it.el.style.setProperty("clip-path", f.clipPath);
        it.clip = f.clipPath;
      }
      if (it.chars && f.typed !== null && f.typed !== it.typed) {
        const n = f.typed;
        it.chars.forEach((span, j) => {
          span.style.visibility = j < n ? "visible" : "hidden";
        });
        it.typed = n;
      }
    }
  }

  return {
    setTime,
    cueCount: items.length,
    destroy(): void {
      stage.remove();
    },
  };
}
